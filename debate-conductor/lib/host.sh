#!/usr/bin/env bash
# Host defaults are local to debate-conductor; the shared registry remains unchanged.
# Source registry.sh before calling these functions.

debate_conductor_host() {
  case "${DEBATE_CONDUCTOR_PM_HOST:-claude}" in
    claude|codex|agy) printf '%s\n' "${DEBATE_CONDUCTOR_PM_HOST:-claude}" ;;
    *) echo 'debate-conductor: DEBATE_CONDUCTOR_PM_HOST must be claude, codex or agy' >&2; return 2 ;;
  esac
}

debate_conductor_default_role() {
  local role="$1" gen="${2:-}" host
  host="$(debate_conductor_host)" || return $?
  case "$role:$host" in
    generator:agy) printf 'claude\n' ;;
    generator:*) printf 'agy\n' ;;
    critic:agy)
      if [ "$gen" = "codex" ]; then printf 'claude\n'
      else printf 'codex\n'; fi
      ;;
    critic:claude)
      if [ "$gen" = "codex" ]; then printf 'agy\n'
      else printf 'codex\n'; fi
      ;;
    critic:codex)
      if [ "$gen" = "claude" ] || [ "$gen" = "claude-write" ]; then printf 'agy\n'
      else printf 'claude\n'; fi
      ;;
    *) echo "debate-conductor: unknown role '$role'" >&2; return 2 ;;
  esac
}

debate_conductor_normalize_model() {
  local m="${1:-}"
  [ -n "$m" ] || return 0
  if registry_model_exists "$m" 2>/dev/null; then
    printf '%s\n' "$m"
    return 0
  fi
  case "$m" in
    antigravity)
      printf 'agy\n'; return 0 ;;
    kimi)
      if registry_model_exists "kimi-code" 2>/dev/null; then
        printf 'kimi-code\n'; return 0
      fi
      ;;
  esac
  printf '%s\n' "$m"
}

debate_conductor_unknown_model_hint() {
  case "${1:-}" in
    kimi|kimi-code)
      printf 'run: agent-team-models preset add kimi-code, or agent-team-models list' ;;
    *)
      printf 'run: agent-team-models list' ;;
  esac
}

debate_conductor_resolve_role() {
  local role="$1" cli="${2:-}" gen="${3:-}"
  local key="debate-conductor.$role" cfg
  if [ -n "$cli" ]; then debate_conductor_normalize_model "$cli"; return 0; fi
  case "$role" in
    generator)
      if [ -n "${DEBATE_GENERATOR_MODEL:-}" ]; then debate_conductor_normalize_model "$DEBATE_GENERATOR_MODEL"; return 0; fi
      if [ -n "${DEBATE_PRIMARY_GEN:-}" ]; then debate_conductor_normalize_model "$DEBATE_PRIMARY_GEN"; return 0; fi
      ;;
    critic)
      if [ -n "${DEBATE_CRITIC_MODEL:-}" ]; then debate_conductor_normalize_model "$DEBATE_CRITIC_MODEL"; return 0; fi
      ;;
    *) echo "debate-conductor: unknown role '$role'" >&2; return 2 ;;
  esac
  # A malformed config is rc 3 here, not "no binding" (#133).
  cfg="$(registry_config_role "$key")" || return 3
  if [ -n "$cfg" ]; then debate_conductor_normalize_model "$cfg"; return 0; fi
  debate_conductor_default_role "$role" "$gen"
}

# Check availability and, for Claude under a non-Claude PM, login. Authentication and
# billing stay under Claude Code's own configuration.
# A second argument is a command value already resolved, checked as given:
# debate.sh's preflight keeps the value it checked and hands it to the role (#353).
debate_conductor_check_cli() {
  local model="$1" bin host out rc=0 seen
  host="$(debate_conductor_host)" || return $?
  if [ "$#" -ge 2 ]; then bin="$2"; else bin="$(registry_resolve_command "$model")" || return $?; fi
  # An executable file on PATH, not a shell function of that name (#370).
  if ! registry_command_path "$bin" >/dev/null; then
    printf 'debate-conductor: CLI not found: %s (model=%s)\n' "$bin" "$model" >&2
    return 2
  fi
  [ "$host" != claude ] || return 0
  case "$model:${bin##*/}" in
    claude:*|claude-write:*|*:claude|*:claude.exe) ;;
    *) return 0 ;;
  esac
  out="$(command -- "$bin" auth status --json 2>/dev/null)" || rc=$?
  if [ "$rc" -eq 0 ] && printf '%s' "$out" |
       jq -se 'length == 1 and (.[0] | type) == "object" and .[0].loggedIn == true' >/dev/null 2>&1; then
    return 0
  fi
  # A sandbox that hides Keychain makes a logged-in Claude report exactly what a
  # logged-out one does (loggedIn: false, rc 1), so report what was observed and
  # leave the verdict to whoever knows whether this ran with host approval (#127).
  # CODEX_SANDBOX is printed as a fact, never branched on: it is a hint, not proof.
  seen="$(printf '%s' "$out" | jq -rs 'if length == 1 and (.[0] | type) == "object" and (.[0] | has("loggedIn"))
    then "loggedIn=\(.[0].loggedIn | tojson)" else "no login status" end' 2>/dev/null)" || seen=""
  [ -n "$seen" ] || seen="no login status"
  printf 'debate-conductor: Claude login unverified in this environment (auth status: %s, rc=%s%s); no invocation started\n' \
    "$seen" "$rc" "${CODEX_SANDBOX:+, CODEX_SANDBOX=$CODEX_SANDBOX}" >&2
  if [ "$host" = agy ]; then
    echo 'debate-conductor: a sandbox can hide the login (for example macOS Keychain); stop and check claude auth status in your own terminal, or explicitly choose a non-Claude model for this role. Do not change credentials or retry auth probes automatically.' >&2
  else
    echo 'debate-conductor: a sandbox can hide the login (for example macOS Keychain); rerun this same command once with host approval, or choose a non-Claude model for this role. If an approved run still fails, check claude auth status in your own terminal.' >&2
  fi
  return 2
}

# debate_conductor_with_cli BIN COMMAND [ARGS...] — run COMMAND with the
# registry's REGISTRY_CMD_OVERRIDE set to BIN, without exporting it: the role's
# CLI must not inherit it, or a registry user that CLI starts (the runtime, a
# wrapper that does not set it) would run BIN for its own roles. A subshell, so
# nothing outlives the call; unset first, because a caller's exported variable
# keeps its export attribute through an assignment; allexport off for the
# assignment, which would export it again. No other variable is named here, as
# under allexport that one would reach the CLI instead.
debate_conductor_with_cli() (
  unset -v REGISTRY_CMD_OVERRIDE
  case $- in
    *a*) set +a; REGISTRY_CMD_OVERRIDE=$1; set -a ;;
    *) REGISTRY_CMD_OVERRIDE=$1 ;;
  esac
  shift
  "$@"
)

# Prompt note for workspace-aware models (agy) explaining headless execution
# constraints so the model does not trigger an auto-denied shell command (#213).
debate_conductor_agy_exec_note() {
  cat <<'EOF'
# Execution environment
You are running in non-interactive headless print mode (`--input-format text --output-format text`). Interactive permission prompts are impossible and any unapproved `run_command` call is **auto-denied**, which aborts the round immediately.
- Answer directly from `<user_question>` / `<user_context>` (or `<review_target>` / `<research_context>`).
- Do **not** call `run_command` (`rg`, `grep`, `find`, `ls`, `cat`, `head`, `tail`, pipes `|`, `&&`, `||`, `;`, `2>/dev/null`, `$()`, backticks).
- If you need to check a file in the current workspace, use `read_file` on a workspace-relative path (at most a few targeted files) and never access paths outside the current workspace.
EOF
}

# ---- Log directories (#373) -------------------------------------------------
# Copied from dev-trio/lib/host.sh, _dev_trio_dir_mode_owner through
# dev_trio_prepare_log_dir, with only the names changed;
# tests/test_vendored_copies.py keeps the two copies the same. Its comments
# speak of dev-trio's callers: here debate.sh and the role wrappers call
# debate_conductor_prepare_log_dir after loading the registry, and nothing
# calls debate_conductor_check_platform before that.
_DEBATE_CONDUCTOR_OS=$(uname -s) || _DEBATE_CONDUCTOR_OS=unknown

# Keep input-bearing artifacts in a directory another user cannot replace.
# Existing directories are inspected, never chmodded. A root/current-user-owned
# sticky ancestor (such as /tmp) is safe for a caller-owned child directory.
_debate_conductor_dir_mode_owner() {
  if [ "$_DEBATE_CONDUCTOR_OS" = Darwin ]; then
    /usr/bin/stat -L -f '%Mp%Lp %u %g' "$1"
  else
    stat -L -c '%a %u %g' "$1"
  fi
}

# Split _debate_conductor_dir_mode_owner's output into mode (as a number), owner and
# gid, which the caller declares local. stat prints octal digits and two
# decimal ids, one space apart. Any other text would make $((8#...)) an
# arithmetic error, which abandons the caller's whole command (its `||` and
# `if` never run), or would read as a different, valid-looking record. The
# whole string is matched, so an embedded newline is refused, and the split
# does not depend on IFS.
_debate_conductor_read_mode_owner() {
  local re='^([01234567]+) ([0123456789]+) ([0123456789]+)$'
  if [[ $2 =~ $re ]]; then
    mode=$((8#${BASH_REMATCH[1]})) owner=${BASH_REMATCH[2]} gid=${BASH_REMATCH[3]}
    return 0
  fi
  printf 'debate-conductor: cannot read the mode and owner of %q (stat printed %q)\n' "$1" "$2" >&2
  return 1
}

_debate_conductor_symlink_owner() {
  if [ "$_DEBATE_CONDUCTOR_OS" = Darwin ]; then
    /usr/bin/stat -f '%u' "$1"
  else
    stat -c '%u' "$1"
  fi
}

# macOS ACL allow entries can grant writes independently of mode bits. ls may
# print a UUID instead of a username. Parse either representation and reject a
# UUID allow entry if directory services cannot resolve the caller's UUID.
_debate_conductor_darwin_acl_listing_safe() {
  /usr/bin/awk -v caller="$1" -v caller_uuid="$2" '
    BEGIN { caller_uuid = toupper(caller_uuid) }
    NR == 1 { next }
    /^[[:space:]]*[0-9]+:/ {
      ace = $0
      sub(/^[[:space:]]*[0-9]+:[[:space:]]*/, "", ace)
      if (ace ~ /[[:space:]]allow[[:space:]]/) {
        sub(/[[:space:]]allow[[:space:]].*$/, "", ace)
        sub(/[[:space:]]inherited$/, "", ace)
        if (ace != "user:" caller && toupper(ace) != caller_uuid) bad = 1
      } else if (ace !~ /[[:space:]]deny[[:space:]]/) bad = 1
      next
    }
    NF { bad = 1 }
    END { exit bad }
  '
}

_debate_conductor_darwin_acl_safe() {
  local listing caller_uuid=""
  # -q prints a newline in the name as '?', so the name stays on the first
  # line, which the parser skips, and cannot be read as an ACL entry.
  listing=$(LC_ALL=C /bin/ls -ldeq "$1" 2>/dev/null) || return 1
  case "$listing" in
    *" allow "*) caller_uuid=$(/usr/bin/dsmemberutil getuuid -U "$2" 2>/dev/null) || caller_uuid="" ;;
  esac
  printf '%s\n' "$listing" | _debate_conductor_darwin_acl_listing_safe "$2" "$caller_uuid"
}

# A matching user/group name alone does not establish that a group is private.
# Only macOS uses this exception. Linux account enumeration cannot establish
# exclusive access to a group-writable ancestor across all local NSS sources.
_debate_conductor_private_group_gid() {
  local user_name group_name gid group_record user_records
  [ "$_DEBATE_CONDUCTOR_OS" = Darwin ] || return 1
  user_name=$(id -un) && group_name=$(id -gn) && gid=$(id -g) || return 1
  [ -n "$user_name" ] && [ "$user_name" = "$group_name" ] || return 1
  group_record=$(dscacheutil -q group -a gid "$gid") || return 1
  user_records=$(dscacheutil -q user) || return 1
  printf '%s\n' "$group_record" | awk -v user="$user_name" -v gid="$gid" '
    $1 == "name:" { names++; if ($2 != user) bad = 1 }
    $1 == "gid:" { gids++; if ($2 != gid) bad = 1 }
    $1 == "users:" { for (i = 2; i <= NF; i++) if ($i != user) bad = 1 }
    END { exit (bad || names != 1 || gids != 1) }
  ' || return 1
  printf '%s\n' "$user_records" | awk -v user="$user_name" -v gid="$gid" '
    $1 == "name:" { name = $2 }
    $1 == "gid:" && $2 == gid { if (name == user) own = 1; else bad = 1 }
    END { exit (bad || !own) }
  ' || return 1
  printf '%s\n' "$gid"
}

_debate_conductor_check_log_ancestors() {
  local path="$1" team_dir="$2" uid="$3" private_gid="$4" caller="${5:-}"
  if [ "$_DEBATE_CONDUCTOR_OS" = Darwin ] && [ -z "$caller" ]; then
    caller=$(id -un) || return 1
  fi
  while :; do
    _debate_conductor_check_log_entry "$path" "$team_dir" "$uid" "$private_gid" "$caller" || return 1
    [ "$path" != / ] || break
    # A command substitution drops trailing newlines, which would move the
    # check from "logs<LF>" to "logs". dirname and pwd -P print exactly one
    # newline: the sentinel keeps the name, and ${var%??} removes "<LF>x".
    path=$(dirname "$path" && printf x) || return 1
    path=${path%??}
  done
}

# One link or directory of a log path: the link's own owner, then (through
# the link) the directory's ACL, owner and mode; the team rule when path is
# team_dir. caller is the account name the macOS ACL check compares with.
_debate_conductor_check_log_entry() {
  local path="$1" team_dir="$2" uid="$3" private_gid="$4" caller="$5" mode owner gid details link_owner repair
  if [ -L "$path" ]; then
    link_owner=$(_debate_conductor_symlink_owner "$path") || return 1
    if [ "$link_owner" != 0 ] && [ "$link_owner" != "$uid" ]; then
      echo "debate-conductor: unsafe log symlink: $path (must be owned by root or the caller)" >&2
      return 1
    fi
  fi
  if [ "$_DEBATE_CONDUCTOR_OS" = Darwin ] && ! _debate_conductor_darwin_acl_safe "$path" "$caller"; then
    echo "debate-conductor: unsafe log ACL: $path (allow entry for another principal or ACL unreadable)" >&2
    return 1
  fi
  details=$(_debate_conductor_dir_mode_owner "$path") || return 1
  _debate_conductor_read_mode_owner "$path" "$details" || return 1
  if [ "$path" = "$team_dir" ]; then
    if [ "$owner" != "$uid" ]; then
      echo "debate-conductor: unsafe team log directory: $path (must be caller-owned)" >&2
      return 1
    elif (( (mode & 0022) != 0 )); then
      printf 'debate-conductor: unsafe team log directory: %s (remove group/other write: chmod go-w %q)\n' "$path" "$path" >&2
      return 1
    fi
  elif [ "$owner" != 0 ] && [ "$owner" != "$uid" ]; then
    echo "debate-conductor: unsafe log ancestor: $path (must be owned by root or the caller)" >&2
    return 1
  elif (( (mode & 0022) != 0 )); then
    if (( (mode & 01000) != 0 )); then
      : # Trusted sticky directory such as /tmp.
    elif [ "$_DEBATE_CONDUCTOR_OS" = Darwin ] && (( (mode & 0002) == 0 )) && [ "$owner" = "$uid" ] \
         && [ "$gid" = "$private_gid" ]; then
      : # Caller-owned ancestor in the caller's user-private group.
    else
      if (( (mode & 0022) == 0022 )); then
        repair='chmod go-w'
      elif (( (mode & 0020) != 0 )); then
        repair='chmod g-w'
      else
        repair='chmod o-w'
      fi
      if [ "$owner" = 0 ]; then
        printf 'debate-conductor: unsafe log ancestor: %s (owned by root; choose a private log root or ask an administrator to run %s %q)\n' \
          "$path" "$repair" "$path" >&2
      else
        printf 'debate-conductor: unsafe log ancestor: %s (remove group/other write: %s %q)\n' \
          "$path" "$repair" "$path" >&2
      fi
      return 1
    fi
  fi
}

# Follow the absolute path $1 one component at a time, as the kernel does,
# over what exists, and check each link and directory before it is read or
# entered (#347). The spelling's ancestors and the physical path's miss a link
# spelled "link/" and anything a link's target goes through. Sets walk_dir,
# the physical directory the existing part leads to, and walk_rest, the
# components of $1 from the first missing one ("" when all of it exists;
# without "" or "." components), which the caller declares local.
# With a fifth argument, $1 is relative to that directory, which the caller
# has walked already, and the walk starts there instead of at "/".
# Status 1: refused.
_debate_conductor_walk_log_path() {
  # linked holds what links expanded to and is taken first; rest is what is
  # left of $1 itself.
  local rest="$1" uid="$2" private_gid="$3" caller="$4" start="${5:-}" linked="" from_link part path target links=0
  walk_rest=""
  if [ -n "$start" ]; then
    walk_dir=$start
  else
    walk_dir=/
    _debate_conductor_check_log_entry / "" "$uid" "$private_gid" "$caller" || return 1
  fi
  while [ -n "$linked" ] || [ -n "$rest" ]; do
    if [ -n "$linked" ]; then
      from_link=1
      case "$linked" in
        */*) part=${linked%%/*} linked=${linked#*/} ;;
        *) part=$linked linked="" ;;
      esac
    else
      from_link=0
      case "$rest" in
        */*) part=${rest%%/*} rest=${rest#*/} ;;
        *) part=$rest rest="" ;;
      esac
    fi
    case "$part" in
      ''|.) continue ;;
      ..)
        walk_dir=$(dirname "$walk_dir" && printf x) || return 1
        walk_dir=${walk_dir%??}
        continue ;;
    esac
    path="${walk_dir%/}/$part"
    if [ -L "$path" ]; then
      _debate_conductor_check_log_entry "$path" "" "$uid" "$private_gid" "$caller" || return 1
      links=$((links + 1))
      if [ "$links" -gt 40 ]; then
        printf 'debate-conductor: more than 40 links in the log path at %q\n' "$path" >&2
        return 1
      fi
      # -n: macOS readlink adds no newline to a target that ends in one, so
      # the sentinel would take the target's own.
      target=$(readlink -n "$path" && printf x) || return 1
      target=${target%?}
      if [ -z "$target" ]; then
        printf 'debate-conductor: cannot read the log path link %q\n' "$path" >&2
        return 1
      fi
      case "$target" in /*) walk_dir=/ ;; esac
      linked="$target/$linked"
    elif [ -d "$path" ]; then
      _debate_conductor_check_log_entry "$path" "" "$uid" "$private_gid" "$caller" || return 1
      walk_dir=$path
    elif [ -e "$path" ]; then
      printf 'debate-conductor: log path component is not a directory: %q\n' "$path" >&2
      return 1
    elif [ "$from_link" = 1 ]; then
      # mkdir -p would create what a link points at, wherever that is.
      printf 'debate-conductor: a link in the log path leads to nothing at %q\n' "$path" >&2
      return 1
    else
      # The rest is created by mkdir -p, which would resolve a ".." against
      # directories no check has seen.
      rest="$part/$rest"
      while [ -n "$rest" ]; do
        case "$rest" in
          */*) part=${rest%%/*} rest=${rest#*/} ;;
          *) part=$rest rest="" ;;
        esac
        case "$part" in
          ''|.) ;;
          ..)
            printf 'debate-conductor: ".." follows %q, which is not there\n' "${walk_dir%/}/${walk_rest%%/*}" >&2
            return 1 ;;
          *) walk_rest="${walk_rest:+$walk_rest/}$part" ;;
        esac
      done
      return 0
    fi
  done
}

# Native Windows shells are refused: POSIX modes cannot establish privacy
# there. In Git Bash and MSYS2 on windows-latest (2026-10-07) NTFS was mounted
# noacl, so chmod 700 read back 755 and the Windows grants did not change; the
# directory checks below accepted all four probed paths and the descriptor
# check rejected every new log (0644). The wrappers call this before loading
# anything that needs jq or a model CLI; debate_conductor_prepare_log_dir repeats it
# for every other caller.
debate_conductor_check_platform() {
  case "$_DEBATE_CONDUCTOR_OS" in
    MINGW*|MSYS*|CYGWIN*)
      echo 'debate-conductor: native Windows shells (Git Bash, MSYS2, Cygwin) are not supported; run Claude Code inside WSL' >&2
      return 2 ;;
  esac
}

# Check the existing path before creating anything, then return the physical
# team directory so artifact paths cannot re-traverse a validated symlink.
# Status 3: mkdir ran and could not create the directory (a file-system
# error, with mkdir's message on stderr). Status 2: refused, or it could not
# be checked. The walk's refusals come before mkdir runs, so they are 2 even
# where mkdir would also have failed (a ".." or a newline in the new part, a
# link to nothing, a component that is not a directory). The checks after
# mkdir can refuse with 2 as well.
# Not 1: an expansion error abandons the caller's command before a
# `|| return 2` runs, and inside $(...) that ends the subshell with 1, so a 1
# can be a failed check.
debate_conductor_prepare_log_dir() {
  local requested="$1" physical uid caller private_gid existing existing_physical team_arg mkdir_rc
  local walk_dir walk_rest created created_in
  case "$requested" in /*) ;; *) requested="$PWD/$requested" ;; esac
  debate_conductor_check_platform || return 2
  case "$_DEBATE_CONDUCTOR_OS" in Darwin|Linux) ;; *) echo 'debate-conductor: unsupported OS for log validation' >&2; return 2 ;; esac
  uid=$(id -u) || return 2
  # Only the macOS ACL check needs the caller's name; a Linux process may run
  # under a uid with no account entry (a container), and is checked by uid.
  caller=""
  private_gid=-1
  if [ "$_DEBATE_CONDUCTOR_OS" = Darwin ]; then
    caller=$(id -un) || caller=""
    if [ -z "$caller" ]; then
      echo 'debate-conductor: cannot identify caller for log ACL validation' >&2
      return 2
    fi
    private_gid=$(_debate_conductor_private_group_gid) || private_gid=-1
  fi
  existing="$requested"
  while [ ! -e "$existing" ] && [ ! -L "$existing" ]; do
    existing=$(dirname "$existing" && printf x) || return 2
    existing=${existing%??}
  done
  existing_physical=$(cd -P "$existing" && pwd -P && printf x) || return 2
  existing_physical=${existing_physical%??}
  team_arg=""
  [ "$existing" != "$requested" ] || team_arg="$existing"
  _debate_conductor_check_log_ancestors "$existing" "$team_arg" "$uid" "$private_gid" "$caller" || return 2
  team_arg=""
  [ "$existing" != "$requested" ] || team_arg="$existing_physical"
  _debate_conductor_check_log_ancestors "$existing_physical" "$team_arg" "$uid" "$private_gid" "$caller" || return 2
  _debate_conductor_walk_log_path "$requested" "$uid" "$private_gid" "$caller" || return 2
  # The check after mkdir would come too late for a new name: it is refused
  # here, before anything is made.
  case "$walk_rest" in
    *$'\n')
      printf 'debate-conductor: log directory name ends in a newline: %q\n' "${walk_dir%/}/$walk_rest" >&2
      return 2 ;;
  esac
  created=$walk_rest created_in=$walk_dir
  # mkdir reports its failure as 1 (BSD, GNU and uutils alike). Any other
  # status is a mkdir that never ran (126, 127) or died of a signal: 2.
  mkdir_rc=0
  (umask 077; mkdir -p "$requested") || mkdir_rc=$?
  case "$mkdir_rc" in 0) ;; 1) return 3 ;; *) return 2 ;; esac
  physical=$(cd -P "$requested" && pwd -P && printf x) || return 2
  physical=${physical%??}
  # Callers read the printed path with $(...), which would drop this newline.
  case "$physical" in
    *$'\n')
      printf 'debate-conductor: log directory name ends in a newline: %q\n' "$physical" >&2
      return 2 ;;
  esac
  _debate_conductor_check_log_ancestors "$physical" "$physical" "$uid" "$private_gid" "$caller" || return 2
  _debate_conductor_check_log_ancestors "$requested" "$requested" "$uid" "$private_gid" "$caller" || return 2
  # What mkdir made, walked from the directory it was made in: everything
  # before that was walked above, and each entry of it is the caller's or
  # root's where nobody else can replace it, so it is still what was checked.
  if [ -n "$created" ]; then
    _debate_conductor_walk_log_path "$created" "$uid" "$private_gid" "$caller" "$created_in" || return 2
    if [ -n "$walk_rest" ]; then
      printf 'debate-conductor: log directory %q is not there after mkdir\n' "$requested" >&2
      return 2
    fi
  fi
  printf '%s\n' "$physical"
}

# debate_conductor_prepare_log_dir for a team's run files: same output and statuses, and
# a team directory that this call creates is kept out of Git by a .gitignore
# holding `*`, which covers itself too. Without it `git add -A` takes the
# transcripts. Copied from dev-trio's dev_trio_prepare_team_log_dir;
# tests/test_vendored_copies.py keeps the two the same.
# A directory that was there before is left alone, empty or not: it may be the
# user's (a link, or DEBATE_LOG_DIR set to a source tree), and `*` would hide
# their files from Git.
# Known limits, both within the moment between the look and the write: a
# directory that another process of the caller's makes at this very path then
# counts as this call's, and a run that is killed then leaves a directory that
# no later run adds the file to.
debate_conductor_prepare_team_log_dir() {
  local existed=1 dir path
  [ -e "$1" ] || existed=0
  dir=$(debate_conductor_prepare_log_dir "$1") || return $?
  if [ "$existed" -eq 0 ]; then
    path="$dir/.gitignore"
    # noclobber: of two runs that start together, one makes the file. The inner
    # subshell's stdout is the file, because after a failed write Bash 3.2
    # prints the text again on whatever stdout is.
    ( umask 077; set -C; ( printf '*\n' ) > "$path" ) 2>/dev/null || true
    # The run works without the file, so this is only a warning.
    [ -s "$path" ] || printf 'debate-conductor: could not write %q; Git may list the files of this run\n' "$path" >&2 || true
  fi
  printf '%s\n' "$dir"
}

# debate_conductor_check_log_path PATH [TEAM] — the walk debate_conductor_prepare_log_dir
# makes over the existing part of the absolute PATH, as spelled. No directory is
# created. With TEAM, a validated team id, PATH is a log base and PATH/TEAM, if
# it exists, must be a directory under the log-directory rule and not a link:
# a context's log_dir is log_base/team, and debate.sh would write elsewhere.
# The path set below is the base's either way.
# For a caller that needs PATH's physical spelling before debate.sh sees it
# (prepare-view.sh), so that a link through a directory others may write is
# still seen. 0 when every existing link and directory passes, with
# DEBATE_CONDUCTOR_LOG_PATH set to the physical path: the directory the
# existing part leads to, then the missing components. The walk builds it one
# component at a time and no command substitution cuts it, so a name ending in
# a newline keeps it. 2 when one is refused or the walk could not run.
DEBATE_CONDUCTOR_LOG_PATH=""
debate_conductor_check_log_path() {
  local uid caller="" private_gid=-1 walk_dir walk_rest team_dir
  DEBATE_CONDUCTOR_LOG_PATH=""
  case "$1" in *$'\n'*|*$'\r'*) echo 'debate-conductor: line breaks in log paths are unsupported' >&2; return 2 ;; esac
  case "$1" in /*) ;; *) echo 'debate-conductor: log path must be absolute' >&2; return 2 ;; esac
  debate_conductor_check_platform || return 2
  case "$_DEBATE_CONDUCTOR_OS" in Darwin|Linux) ;; *) echo 'debate-conductor: unsupported OS for log validation' >&2; return 2 ;; esac
  uid=$(id -u) || return 2
  if [ "$_DEBATE_CONDUCTOR_OS" = Darwin ]; then
    caller=$(id -un) || caller=""
    if [ -z "$caller" ]; then
      echo 'debate-conductor: cannot identify caller for log ACL validation' >&2
      return 2
    fi
    private_gid=$(_debate_conductor_private_group_gid) || private_gid=-1
  fi
  _debate_conductor_walk_log_path "$1" "$uid" "$private_gid" "$caller" || return 2
  if [ -n "$walk_rest" ]; then
    DEBATE_CONDUCTOR_LOG_PATH="${walk_dir%/}/$walk_rest"
  else
    DEBATE_CONDUCTOR_LOG_PATH=$walk_dir
  fi
  [ -n "${2:-}" ] || return 0
  team_dir="${DEBATE_CONDUCTOR_LOG_PATH%/}/$2"
  if [ -L "$team_dir" ]; then
    printf 'debate-conductor: team log directory is a link: %s (make it a real directory; continue a debate already in it by its physical path)\n' "$team_dir" >&2
    return 2
  elif [ -d "$team_dir" ]; then
    _debate_conductor_check_log_entry "$team_dir" "$team_dir" "$uid" "$private_gid" "$caller" || return 2
  elif [ -e "$team_dir" ]; then
    printf 'debate-conductor: team log directory is not a directory: %q\n' "$team_dir" >&2
    return 2
  fi
}
