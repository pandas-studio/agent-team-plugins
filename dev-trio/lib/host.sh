#!/usr/bin/env bash
# Host defaults are local to dev-trio; the shared registry remains unchanged.
# Source registry.sh before calling these functions.
_DEV_TRIO_OS=$(uname -s) || _DEV_TRIO_OS=unknown

dev_trio_host() {
  case "${DEV_TRIO_PM_HOST:-claude}" in
    claude|codex) printf '%s\n' "${DEV_TRIO_PM_HOST:-claude}" ;;
    *) echo 'dev-trio: DEV_TRIO_PM_HOST must be claude or codex' >&2; return 2 ;;
  esac
}

# dev_trio_resolve_role <role> [cli-model] — a non-empty cli-model (a wrapper's
# --model) wins over env, config binding and host default.
dev_trio_resolve_role() {
  local host bound="" cli="${2:-}"
  host="$(dev_trio_host)" || return $?
  if [ "$host" = codex ] && [ "$1" = reviewer ] && [ -z "$cli" ] \
     && [ -z "${DEV_TRIO_REVIEWER_MODEL:-}" ]; then
    # A malformed config is rc 3 here, not "no binding" (#133).
    bound="$(registry_config_role dev-trio.reviewer)" || return 3
    if [ -z "$bound" ]; then
      printf 'claude\n'
      return 0
    fi
  fi
  registry_resolve_role dev-trio "$1" "$cli"
}

# dev_trio_independence <model-id> <pm-host> — one line of JSON saying whether
# the model runs another CLI than the PM host:
#   {"basis":"pm-host","model_family":<string|null>,"independent":<true|false|null>}
# model_family is the last path component of the definition's `command`,
# lower-cased (A-Z only), without one trailing ".exe" (dev_trio_check_cli takes claude.exe
# for Claude too); null when the definition has no command or that leaves
# nothing. independent says whether it differs from the PM host, lower-cased;
# null when the family is. jq compares them: a shell `case` follows nocasematch.
#
# It compares CLI programs, as the models config declares them: not the LLM a
# CLI picks, not an executable a *_CLI override points the model at, and not
# what a wrapper named as `command` starts.
#
# The definition is read once, and the bytes the definition rule accepted are
# the bytes the family comes from. rc 3 with the reason on stderr when it
# cannot be read, the model is not registered, the definition breaks the rule,
# or the family cannot be worked out; nothing is printed then.
dev_trio_independence() {
  local def out || return 3
  def="$(_registry_model_def "$1")" || {
    printf "dev-trio: cannot read the definition of model '%s' for its CLI family\n" "$1" >&2
    return 3
  }
  if [ -z "$def" ] || [ "$def" = null ]; then
    printf "dev-trio: cannot tell the CLI family of model '%s': it is not registered\n" "$1" >&2
    return 3
  fi
  registry_check_def "$1" "$def" || return 3
  # A failed jq is not an answer, whatever it printed first (#294).
  out="$(printf '%s' "$def" | jq -c --arg host "$2" '
    ((.command // "") | split("/") | (last // "") | ascii_downcase | rtrimstr(".exe")) as $family
    | {basis: "pm-host",
       model_family: (if $family == "" then null else $family end),
       independent: (if $family == "" then null else $family != ($host | ascii_downcase) end)}' 2>/dev/null)" \
    && [ -n "$out" ] || {
    printf "dev-trio: cannot work out the CLI family of model '%s'\n" "$1" >&2
    return 3
  }
  printf '%s\n' "$out"
}

# Check availability and, for Claude, login. Authentication and billing stay
# under Claude Code's own configuration; both subscription and API auth work.
dev_trio_check_cli() {
  local model="$1" bin host out rc=0 seen
  # Set to "failed" only by a failed login probe; cleared first so an inherited
  # value never outlives an earlier return. Read in the caller's shell (the
  # function must not run in a subshell), e.g. by ask-researcher.sh.
  DEV_TRIO_LOGIN_CHECK=
  host="$(dev_trio_host)" || return $?
  bin="$(registry_resolve_command "$model")" || return $?
  # An executable file on PATH, not a shell function of that name (#370).
  if ! registry_command_path "$bin" >/dev/null; then
    printf 'dev-trio: CLI not found: %s (model=%s)\n' "$bin" "$model" >&2
    return 2
  fi
  [ "$host" = codex ] || return 0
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
  DEV_TRIO_LOGIN_CHECK=failed
  printf 'dev-trio: Claude login unverified in this environment (auth status: %s, rc=%s%s); no invocation started\n' \
    "$seen" "$rc" "${CODEX_SANDBOX:+, CODEX_SANDBOX=$CODEX_SANDBOX}" >&2
  echo 'dev-trio: a sandbox can hide the login (for example macOS Keychain); rerun this same command once with host approval. If an approved run still fails, check claude auth status in your own terminal.' >&2
  return 2
}

# Keep input-bearing artifacts in a directory another user cannot replace.
# Existing directories are inspected, never chmodded. A root/current-user-owned
# sticky ancestor (such as /tmp) is safe for a caller-owned child directory.
_dev_trio_dir_mode_owner() {
  if [ "$_DEV_TRIO_OS" = Darwin ]; then
    /usr/bin/stat -L -f '%Mp%Lp %u %g' "$1"
  else
    stat -L -c '%a %u %g' "$1"
  fi
}

# Split _dev_trio_dir_mode_owner's output into mode (as a number), owner and
# gid, which the caller declares local. stat prints octal digits and two
# decimal ids, one space apart. Any other text would make $((8#...)) an
# arithmetic error, which abandons the caller's whole command (its `||` and
# `if` never run), or would read as a different, valid-looking record. The
# whole string is matched, so an embedded newline is refused, and the split
# does not depend on IFS.
_dev_trio_read_mode_owner() {
  local re='^([01234567]+) ([0123456789]+) ([0123456789]+)$'
  if [[ $2 =~ $re ]]; then
    mode=$((8#${BASH_REMATCH[1]})) owner=${BASH_REMATCH[2]} gid=${BASH_REMATCH[3]}
    return 0
  fi
  printf 'dev-trio: cannot read the mode and owner of %q (stat printed %q)\n' "$1" "$2" >&2
  return 1
}

_dev_trio_symlink_owner() {
  if [ "$_DEV_TRIO_OS" = Darwin ]; then
    /usr/bin/stat -f '%u' "$1"
  else
    stat -c '%u' "$1"
  fi
}

# macOS ACL allow entries can grant writes independently of mode bits. ls may
# print a UUID instead of a username. Parse either representation and reject a
# UUID allow entry if directory services cannot resolve the caller's UUID.
_dev_trio_darwin_acl_listing_safe() {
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

_dev_trio_darwin_acl_safe() {
  local listing caller_uuid=""
  # -q prints a newline in the name as '?', so the name stays on the first
  # line, which the parser skips, and cannot be read as an ACL entry.
  listing=$(LC_ALL=C /bin/ls -ldeq "$1" 2>/dev/null) || return 1
  case "$listing" in
    *" allow "*) caller_uuid=$(/usr/bin/dsmemberutil getuuid -U "$2" 2>/dev/null) || caller_uuid="" ;;
  esac
  printf '%s\n' "$listing" | _dev_trio_darwin_acl_listing_safe "$2" "$caller_uuid"
}

# A matching user/group name alone does not establish that a group is private.
# Only macOS uses this exception. Linux account enumeration cannot establish
# exclusive access to a group-writable ancestor across all local NSS sources.
_dev_trio_private_group_gid() {
  local user_name group_name gid group_record user_records
  [ "$_DEV_TRIO_OS" = Darwin ] || return 1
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

_dev_trio_check_log_ancestors() {
  local path="$1" team_dir="$2" uid="$3" private_gid="$4" caller="${5:-}"
  if [ "$_DEV_TRIO_OS" = Darwin ] && [ -z "$caller" ]; then
    caller=$(id -un) || return 1
  fi
  while :; do
    _dev_trio_check_log_entry "$path" "$team_dir" "$uid" "$private_gid" "$caller" || return 1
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
_dev_trio_check_log_entry() {
  local path="$1" team_dir="$2" uid="$3" private_gid="$4" caller="$5" mode owner gid details link_owner repair
  if [ -L "$path" ]; then
    link_owner=$(_dev_trio_symlink_owner "$path") || return 1
    if [ "$link_owner" != 0 ] && [ "$link_owner" != "$uid" ]; then
      echo "dev-trio: unsafe log symlink: $path (must be owned by root or the caller)" >&2
      return 1
    fi
  fi
  if [ "$_DEV_TRIO_OS" = Darwin ] && ! _dev_trio_darwin_acl_safe "$path" "$caller"; then
    echo "dev-trio: unsafe log ACL: $path (allow entry for another principal or ACL unreadable)" >&2
    return 1
  fi
  details=$(_dev_trio_dir_mode_owner "$path") || return 1
  _dev_trio_read_mode_owner "$path" "$details" || return 1
  if [ "$path" = "$team_dir" ]; then
    if [ "$owner" != "$uid" ]; then
      echo "dev-trio: unsafe team log directory: $path (must be caller-owned)" >&2
      return 1
    elif (( (mode & 0022) != 0 )); then
      printf 'dev-trio: unsafe team log directory: %s (remove group/other write: chmod go-w %q)\n' "$path" "$path" >&2
      return 1
    fi
  elif [ "$owner" != 0 ] && [ "$owner" != "$uid" ]; then
    echo "dev-trio: unsafe log ancestor: $path (must be owned by root or the caller)" >&2
    return 1
  elif (( (mode & 0022) != 0 )); then
    if (( (mode & 01000) != 0 )); then
      : # Trusted sticky directory such as /tmp.
    elif [ "$_DEV_TRIO_OS" = Darwin ] && (( (mode & 0002) == 0 )) && [ "$owner" = "$uid" ] \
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
        printf 'dev-trio: unsafe log ancestor: %s (owned by root; choose a private log root or ask an administrator to run %s %q)\n' \
          "$path" "$repair" "$path" >&2
      else
        printf 'dev-trio: unsafe log ancestor: %s (remove group/other write: %s %q)\n' \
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
_dev_trio_walk_log_path() {
  # linked holds what links expanded to and is taken first; rest is what is
  # left of $1 itself.
  local rest="$1" uid="$2" private_gid="$3" caller="$4" start="${5:-}" linked="" from_link part path target links=0
  walk_rest=""
  if [ -n "$start" ]; then
    walk_dir=$start
  else
    walk_dir=/
    _dev_trio_check_log_entry / "" "$uid" "$private_gid" "$caller" || return 1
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
      _dev_trio_check_log_entry "$path" "" "$uid" "$private_gid" "$caller" || return 1
      links=$((links + 1))
      if [ "$links" -gt 40 ]; then
        printf 'dev-trio: more than 40 links in the log path at %q\n' "$path" >&2
        return 1
      fi
      # -n: macOS readlink adds no newline to a target that ends in one, so
      # the sentinel would take the target's own.
      target=$(readlink -n "$path" && printf x) || return 1
      target=${target%?}
      if [ -z "$target" ]; then
        printf 'dev-trio: cannot read the log path link %q\n' "$path" >&2
        return 1
      fi
      case "$target" in /*) walk_dir=/ ;; esac
      linked="$target/$linked"
    elif [ -d "$path" ]; then
      _dev_trio_check_log_entry "$path" "" "$uid" "$private_gid" "$caller" || return 1
      walk_dir=$path
    elif [ -e "$path" ]; then
      printf 'dev-trio: log path component is not a directory: %q\n' "$path" >&2
      return 1
    elif [ "$from_link" = 1 ]; then
      # mkdir -p would create what a link points at, wherever that is.
      printf 'dev-trio: a link in the log path leads to nothing at %q\n' "$path" >&2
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
            printf 'dev-trio: ".." follows %q, which is not there\n' "${walk_dir%/}/${walk_rest%%/*}" >&2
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
# anything that needs jq or a model CLI; dev_trio_prepare_log_dir repeats it
# for every other caller.
dev_trio_check_platform() {
  case "$_DEV_TRIO_OS" in
    MINGW*|MSYS*|CYGWIN*)
      echo 'dev-trio: native Windows shells (Git Bash, MSYS2, Cygwin) are not supported; run Claude Code inside WSL' >&2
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
dev_trio_prepare_log_dir() {
  local requested="$1" physical uid caller private_gid existing existing_physical team_arg mkdir_rc
  local walk_dir walk_rest created created_in
  case "$requested" in /*) ;; *) requested="$PWD/$requested" ;; esac
  dev_trio_check_platform || return 2
  case "$_DEV_TRIO_OS" in Darwin|Linux) ;; *) echo 'dev-trio: unsupported OS for log validation' >&2; return 2 ;; esac
  uid=$(id -u) || return 2
  # Only the macOS ACL check needs the caller's name; a Linux process may run
  # under a uid with no account entry (a container), and is checked by uid.
  caller=""
  private_gid=-1
  if [ "$_DEV_TRIO_OS" = Darwin ]; then
    caller=$(id -un) || caller=""
    if [ -z "$caller" ]; then
      echo 'dev-trio: cannot identify caller for log ACL validation' >&2
      return 2
    fi
    private_gid=$(_dev_trio_private_group_gid) || private_gid=-1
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
  _dev_trio_check_log_ancestors "$existing" "$team_arg" "$uid" "$private_gid" "$caller" || return 2
  team_arg=""
  [ "$existing" != "$requested" ] || team_arg="$existing_physical"
  _dev_trio_check_log_ancestors "$existing_physical" "$team_arg" "$uid" "$private_gid" "$caller" || return 2
  _dev_trio_walk_log_path "$requested" "$uid" "$private_gid" "$caller" || return 2
  # The check after mkdir would come too late for a new name: it is refused
  # here, before anything is made.
  case "$walk_rest" in
    *$'\n')
      printf 'dev-trio: log directory name ends in a newline: %q\n' "${walk_dir%/}/$walk_rest" >&2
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
      printf 'dev-trio: log directory name ends in a newline: %q\n' "$physical" >&2
      return 2 ;;
  esac
  _dev_trio_check_log_ancestors "$physical" "$physical" "$uid" "$private_gid" "$caller" || return 2
  _dev_trio_check_log_ancestors "$requested" "$requested" "$uid" "$private_gid" "$caller" || return 2
  # What mkdir made, walked from the directory it was made in: everything
  # before that was walked above, and each entry of it is the caller's or
  # root's where nobody else can replace it, so it is still what was checked.
  if [ -n "$created" ]; then
    _dev_trio_walk_log_path "$created" "$uid" "$private_gid" "$caller" "$created_in" || return 2
    if [ -n "$walk_rest" ]; then
      printf 'dev-trio: log directory %q is not there after mkdir\n' "$requested" >&2
      return 2
    fi
  fi
  printf '%s\n' "$physical"
}

dev_trio_fd_size() {
  if [ "$_DEV_TRIO_OS" = Darwin ]; then
    /usr/bin/stat -L -f '%z' "/dev/fd/$1"
  else
    stat -L -c '%s' "/dev/fd/$1"
  fi
}

dev_trio_fd_matches_path() {
  local format path_id fd_id
  if [ "$_DEV_TRIO_OS" = Darwin ]; then
    # devfs reports its own device number for /dev/fd, even with stat -L.
    # The validated team directory keeps this regular path on one filesystem;
    # another user cannot replace it with a path on a different device.
    format='%i %u'
    path_id=$(/usr/bin/stat -L -f "$format" "$1" 2>/dev/null) || return 1
    fd_id=$(/usr/bin/stat -L -f "$format" "/dev/fd/$2" 2>/dev/null) || return 1
  else
    format='%d %i %u'
    path_id=$(stat -L -c "$format" "$1" 2>/dev/null) || return 1
    fd_id=$(stat -L -c "$format" "/dev/fd/$2" 2>/dev/null) || return 1
  fi
  [ "$path_id" = "$fd_id" ]
}

# Check the descriptor before writing even the first input-bearing header.
dev_trio_new_log_fd_is_private() {
  local path="$1" fd="$2" uid="$3" details mode owner gid size
  [ ! -L "$path" ] && [ -f "$path" ] && [ -f "/dev/fd/$fd" ] || return 1
  # Darwin's /dev/fd mode describes the devfs node, not the opened file.
  # Read metadata through the path, then confirm it still names this fd.
  details=$(_dev_trio_dir_mode_owner "$path") || return 1
  _dev_trio_read_mode_owner "$path" "$details" || return 1
  size=$(dev_trio_fd_size "$fd") || return 1
  [ "$owner" = "$uid" ] && [ "$size" = 0 ] && (( (mode & 0077) == 0 )) \
    && dev_trio_fd_matches_path "$path" "$fd"
}

# dev_trio_prepare_log_dir for a team's run files: same output and statuses, and
# a team directory that this call creates is kept out of Git by a .gitignore
# holding `*`, which covers itself too. Without it `git add -A` takes the
# transcripts, and the next review reads them, because the reviewer is told to
# read every untracked file.
# A directory that was there before is left alone, empty or not: it may be the
# user's (a link, or DEV_TRIO_LOG_DIR set to a source tree), and `*` would hide
# their files from Git.
# Known limits, both within the moment between the look and the write: a
# directory that another process of the caller's makes at this very path then
# counts as this call's, and a run that is killed then leaves a directory that
# no later run adds the file to.
dev_trio_prepare_team_log_dir() {
  local existed=1 dir path
  [ -e "$1" ] || existed=0
  dir=$(dev_trio_prepare_log_dir "$1") || return $?
  if [ "$existed" -eq 0 ]; then
    path="$dir/.gitignore"
    # noclobber: of two runs that start together, one makes the file. The inner
    # subshell's stdout is the file, because after a failed write Bash 3.2
    # prints the text again on whatever stdout is.
    ( umask 077; set -C; ( printf '*\n' ) > "$path" ) 2>/dev/null || true
    # The run works without the file, so this is only a warning.
    [ -s "$path" ] || printf 'dev-trio: could not write %q; Git may list the files of this run\n' "$path" >&2 || true
  fi
  printf '%s\n' "$dir"
}

# ---- agy workspace (#103) ---------------------------------------------------
# Headless agy does not know which directory it was started for. Left to guess,
# it builds `cd <repo> && git …` or `lsof -p $$ || pwd`, which no simple
# command(...) allow-rule matches, and print mode auto-denies them. These give
# the wrappers what to tell it; they apply to any model that defines
# workspace_args (registry_has_workspace), not to a binary name.

# Execute a git probe command bounded by DEV_TRIO_GIT_TIMEOUT and, inside the
# snapshot block, by DEV_TRIO_SNAPSHOT_DEADLINE (#138): the same rule as
# call_timeout in workspace_snapshot.py. Once the deadline has passed, Git is
# not started and the probe returns 124, as a timed-out one does.
# Every python3 that dev-trio starts needs -I. Without it, the current directory,
# which is the project under review, is on the import path: always for `-c`, and
# for a script file when PYTHONPATH has an empty or relative entry.
dev_trio_git_bounded() {
  local repo="$1"; shift
  python3 -I -c '
import math, os, signal, subprocess, sys, time
def main():
    repo = sys.argv[1]
    args = sys.argv[2:]
    try:
        timeout = float(os.environ.get("DEV_TRIO_GIT_TIMEOUT", "10.0"))
    except ValueError:
        timeout = 10.0
    if not math.isfinite(timeout) or timeout <= 0:
        timeout = 10.0
    try:
        deadline = float(os.environ.get("DEV_TRIO_SNAPSHOT_DEADLINE", ""))
    except ValueError:
        deadline = math.nan
    if math.isfinite(deadline):
        timeout = min(timeout, deadline - time.clock_gettime(time.CLOCK_MONOTONIC))
        if timeout <= 0:
            sys.exit(124)
    cmd = ["git", "-c", "core.fsmonitor=false", "-C", repo] + args
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, start_new_session=True)
    try:
        # This helper is for small rev-parse probes; do not use it for diffs.
        data, _ = proc.communicate(timeout=timeout)
        if proc.returncode == 0 and data:
            if len(data) > 8192:
                sys.exit(125)
            sys.stdout.buffer.write(data)
        sys.exit(proc.returncode)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            proc.kill()
        sys.exit(124)
try:
    main()
except Exception:
    # A probe that cannot run is 125, never 1 ("not a commit").
    sys.exit(125)
' "$repo" "$@" 2>/dev/null
}

# The directory handed to --add-dir and named in the prompt.
dev_trio_workspace_root() {
  local root="" bounded_rc=0
  root="$(dev_trio_git_bounded . rev-parse --show-toplevel 2>/dev/null)" || bounded_rc=$?
  # Never repeat a failed bounded probe with an unbounded Git command.
  # A non-repository has no root; another helper failure is diagnosed so a
  # subdirectory cannot silently masquerade as a verified repository root.
  if [ "$bounded_rc" -ne 0 ]; then
    [ "$bounded_rc" -eq 128 ] || echo "dev-trio: bounded workspace root unavailable (rc=$bounded_rc); using cwd" >&2
    pwd
    return 0
  fi
  if [ -n "$root" ]; then
    printf '%s\n' "$root"
  else
    pwd
  fi
}

# Where this root's Git metadata lives when it is outside the root, or nothing.
# agy's terminal sandbox exposes only its workspace directories, so in a linked
# worktree (whose .git is a file naming <common>/worktrees/<name>), a
# --separate-git-dir checkout or a submodule every git command fails with
# "fatal: not a git repository: (null)" (agy 1.5.9, measured 2026-11-15).
# Granting that directory with a second --add-dir was tried and rejected: the
# grant is writable, and agy runs shell commands by default in the
# lexicographically smallest workspace directory, so `<main>/.git` could become
# the working directory and plain `git log` would read the main checkout's
# HEAD (measured 3/3 with a worktree named zz-wt). Instead the wrappers tell
# agy not to use git and give the snapshot more room. Prints the common
# directory if it is outside the root, else the git directory if that is.
# Best effort: any failure prints nothing and returns 0.
dev_trio_git_outside_root() {
  local root="$1" dirs=""
  dirs="$(dev_trio_git_bounded "$root" rev-parse --absolute-git-dir --git-common-dir)" || return 0
  python3 -I -c '
import os, sys
root, out = sys.argv[1], sys.argv[2].split("\n")
if len(out) != 2 or not all(out):
    sys.exit(0)
git_dir, common = (os.path.realpath(os.path.join(root, p)) for p in out)
real_root = os.path.realpath(root)
for d in (common, git_dir):
    if os.path.commonpath([d, real_root]) != real_root:
        print(d)
        break
' "$root" "$dirs" 2>/dev/null || true
}

dev_trio_agy_home() {
  printf '%s\n' "${DEV_TRIO_AGY_HOME:-$HOME/.gemini/antigravity-cli}"
}

# A per-run --log-file path inside agy's own log directory, or nothing. agy
# 1.2.9 given a log path it cannot create still runs, but writes its whole log
# — including the settings' allow list — to stderr, which is the wrapper's
# transcript (measured 2026-09-23: rc 0, 24.8 KB on stderr). A writable
# directory is not enough to know it can (no search permission, a full disk),
# so the file itself is created here, private and new, and only a file that
# exists is offered. In a paired agy 1.2.11 run, a full-volume log reached its
# allocated block limit; agy exited 2 without stderr. With agy 1.2.12, the
# same ask-researcher prompt completed on writable storage but exited 2 on a
# full volume, without an allow-list match in the private transcript. The
# failing syscall was not traced; see docs/agy-open-log-write-failure-149.md.
dev_trio_agy_cli_log() {
  local path
  path="$(dev_trio_agy_home)/log/cli-dev-trio-$1.log"
  ( umask 077 && set -C && : > "$path" ) 2>/dev/null || return 0
  [ -f "$path" ] && [ -w "$path" ] || return 0
  printf '%s\n' "$path"
}

# The fallback when agy's own log directory cannot take that file (a host
# sandbox that blocks agy home, #193): a new private directory under TMPDIR
# holding cli-dev-trio-TAG.log, created empty. Prints the directory, or nothing.
# Without a --log-file, agy writes its whole log — the user's allow list
# included — to stderr, which is the wrapper's transcript (measured with agy
# 1.2.13: all 41 allow rules). The log still holds that list, so it never goes
# in the workspace's log directory; the caller removes the directory when the
# run ends. The directory gets the same checks as a log directory
# (dev_trio_prepare_log_dir: caller-owned, no group/other write, trusted
# ancestors, no foreign ACL entry). A refusal is silent, since it leaves the
# behavior the wrapper had before this fallback. The allocated path is kept
# apart from the validated one so a refusal can still remove what it made.
# The body is its own subshell with its own traps, so the caller's are left
# alone. Until mkdir has decided, HUP/INT/TERM only record a pending exit code
# (#195): mktemp -u names the directory without creating it, and `allocated`
# is set only once mkdir -m 700 has made it, so the abort never removes a
# path this call did not create — not a name another process took first, not
# a symlink. A pending signal is honoured as soon as the abort traps are set.
dev_trio_agy_cli_log_private() (
  allocated=""
  pending=""
  _dev_trio_agy_private_abort() {
    if [ -n "$allocated" ] && [ ! -L "$allocated" ] && [ -d "$allocated" ]; then
      rm -f "$allocated/cli-dev-trio-$1.log" 2>/dev/null
      rmdir "$allocated" 2>/dev/null
    fi
    return 0
  }
  trap 'pending=129' HUP
  trap 'pending=130' INT
  trap 'pending=143' TERM
  candidate=$(mktemp -u -d "${TMPDIR:-/tmp}/dev-trio-agy.XXXXXX" 2>/dev/null) || candidate=""
  # mkdir runs with the three signals ignored, so a process-group signal
  # cannot kill it between creating the directory and reporting success; the
  # helper records the signal meanwhile and honours it right after.
  if [ -n "$candidate" ] && [ -z "$pending" ] \
     && ( trap '' HUP INT TERM; exec mkdir -m 700 "$candidate" ) 2>/dev/null; then
    allocated="$candidate"
  fi
  trap '_dev_trio_agy_private_abort "$1"; exit 129' HUP
  trap '_dev_trio_agy_private_abort "$1"; exit 130' INT
  trap '_dev_trio_agy_private_abort "$1"; exit 143' TERM
  if [ -n "$pending" ]; then
    _dev_trio_agy_private_abort "$1"
    exit "$pending"
  fi
  [ -n "$allocated" ] || exit 0
  dir=$(dev_trio_prepare_log_dir "$allocated" 2>/dev/null) || dir=""
  if [ -n "$dir" ] \
     && ( umask 077 && set -C && : > "$dir/cli-dev-trio-$1.log" ) 2>/dev/null \
     && [ -f "$dir/cli-dev-trio-$1.log" ] && [ -w "$dir/cli-dev-trio-$1.log" ]; then
    printf '%s\n' "$dir"
    exit 0
  fi
  _dev_trio_agy_private_abort "$1"
  exit 0
)

# Prompt section for a workspace-aware model. Kept outside the untrusted tags.
# dev_trio_replace_first TEXT FROM TO: set DEV_TRIO_REPLACED to TEXT with its
# first FROM replaced by TO, matching bytes under a function-local LC_ALL=C.
# ask-reviewer.sh swaps its default focus (ASCII but for one em dash) in a
# prompt that holds the whole snapshot. In a UTF-8 locale bash 3.2 took 0.56 s
# for that swap at 64 KB with one multibyte character in the text, and one
# wrapper run 120 s; under C it took 0.07 s and the run 1.6 s, with the same
# prompt bytes (#142). A FROM that starts with an ASCII byte cannot match
# inside a multibyte character, so the first match is the one UTF-8 finds;
# tests/test_dev_trio_hosts.py compares the two over invalid UTF-8 as well.
dev_trio_replace_first() {
  local LC_ALL=C
  DEV_TRIO_REPLACED="${1/"$2"/$3}"
}

dev_trio_agy_exec_note() {
  cat <<EOF_NOTE
# Execution environment
The repository root is \`$1\`; your working directory is \`$PWD\`. The root is also added to your workspace with --add-dir.
EOF_NOTE
  cat <<'EOF_NOTE'
Tool commands run in headless mode, where a command that no allow-rule matches is denied and ends this run with no answer at all. Keep shell commands to these read-only git forms, one simple command per tool call: `git status`, `git diff`, `git log` and `git show`, with arguments as needed. When the task requires untracked files, use `git status --short --untracked-files=all` instead of `git ls-files` to list them (plain `git status --short` folds an untracked directory into one line); for a tracked directory tree, use `git show HEAD:<dir>`. Read files relevant to the requested scope with your built-in file viewer. No `cd`, no `&&`, `||` or `;`, no pipes, no redirections such as `2>/dev/null`, and no backticks (`` ` ``), `$()` or `$` (even inside `"..."`, which triggers `unquoted_shell_operators`); do not pass code/fences to `git log -S`/`-G`. Read and search files with your built-in file viewer and search tools, not with shell commands such as `cat`, `grep`, `git grep` or `find`. A test runner, build, interpreter such as `python3` or `node`, or script counts as a command you cannot run here: if confirming something would need one, name the command and record the gap in your answer instead. If a command is denied, do not retry a variant of it.
File reads are checked in headless mode too: reading a path outside your workspace is denied and ends this run with no answer at all, whether or not the file exists. Read only paths under the repository root that this prompt, a git command or a directory listing has shown you; never a guessed or placeholder path. An output file your own CLI saved for a truncated command result is readable at the path it reported.
EOF_NOTE
  # Git metadata outside the workspace (dev_trio_git_outside_root): git cannot
  # run, and a denied or failing retry loop costs the answer.
  if [ -n "${3:-}" ]; then
    cat <<EOF_NOTE
Git cannot run in this workspace: its metadata is at \`$3\`, outside the directories your terminal can reach, so every git command fails with \`fatal: not a git repository\`. Do not run any git command. Use the workspace snapshot below, when there is one, for status and diffs, and read files with your built-in file viewer. Where the snapshot or the checklist says to run git, read the named files with your file viewer instead; if something can only be settled with git (history, a file's previous content), record the gap in your answer.
EOF_NOTE
  fi
  # Default reviews already have the full working-tree checklist in their role
  # and focus. A named target should not inherit a whole-tree sweep, while a
  # targetless reviewer focus still uses the role's default checklist.
  if [ "${2:-0}" != 1 ]; then
    cat <<'EOF_NOTE'
Stay within the requested focus. If it names a file or revision range, inspect that target and only files with a concrete dependency needed to understand it. Limit git commands to the named file or range when possible. Do not open another file merely because a status, diff summary, or commit history lists it. In that case, do not run `git status` or sweep other changed or untracked files unless the task explicitly asks about the working tree. If no file or revision range is named, follow the role's default inspection checklist.
EOF_NOTE
  fi
}

# dev_trio_agy_inlined_note GIT_OUTSIDE TAG PATH [TAG PATH ...]: for each input
# file the wrapper copied into the prompt, tell a workspace-aware model which block
# holds it. A focus that names the file's path ("review the plan at
# /tmp/.../plan.md") otherwise sends agy to read_file it, and a path outside
# --add-dir is denied in headless mode, which ends the run with no answer.
# Whether a path is inside the workspace is left to the model, which the
# execution note told the root: the note says outside paths cannot be opened
# and keeps inspection of files inside: with git commands, or with the file
# viewer when GIT_OUTSIDE (dev_trio_git_outside_root, the exec note's third
# argument) is set and the exec note forbids git. Pairs with an empty PATH are
# skipped; prints nothing when none remain. A relative PATH is also shown
# resolved against $PWD, the wrapper's directory, since a focus may name it
# either way. A PATH holding a backtick, LF or CR is not printed: the note
# sits outside the untrusted tags.
dev_trio_agy_inlined_note() {
  local items="" tag path shown inside
  if [ -n "$1" ]; then
    inside="A file inside the workspace may still be read with your file viewer when the task needs it."
  else
    inside="A file inside the workspace may still be inspected with the git commands above when the task needs its diff or history."
  fi
  shift
  while [ "$#" -ge 2 ]; do
    tag="$1"; path="$2"; shift 2
    [ -n "$path" ] || continue
    case "$path" in
      *'`'*|*"
"*|*$'\r'*) shown="a file" ;;
      /*) shown="\`$path\`" ;;
      *) shown="\`$path\` (\`$PWD/$path\`)" ;;
    esac
    items="$items
- \`<$tag>\` holds the full content of $shown."
  done
  [ -n "$items" ] || return 0
  cat <<EOF_NOTE
These input files are already copied into this prompt, each in full inside its own block:$items
Read their content from those blocks rather than opening these paths, even when the focus names one. A path outside the workspace cannot be opened here: the read is denied and ends this run with no answer. $inside
EOF_NOTE
}

# Scan focus string for an explicit revision range A..B or A...B.
# Verifies both endpoints as commits in git before accepting. A range is one
# pair of commits plus one operator, so spellings that resolve to the same pair
# (full and abbreviated SHAs, a ref name) are one range; A..B and A...B are two.
# Returns 0 with the range, 1 when there is no single verified range, 124 when
# a probe timed out, and 3 when a probe failed (anything but 0, 1 for "not a
# commit", or 124).
#
# On 0 it prints two lines. Line 1 is the pin: the commits to diff, resolved
# once, so a ref that moves later cannot change what the snapshot shows (#243).
# A..B pins to <a>..<b>; A...B pins to <merge-base>..<b>, which is what
# `git diff A...B` compares, so the merge base is not recomputed either. A
# three-dot range with no merge base returns 3. Line 2 is the label for the
# prompt: the first accepted spelling, as the focus wrote it.
dev_trio_extract_git_range() {
  # The loops below split on the default IFS, whatever the caller's is (#458).
  # Where the declaration fails (a readonly IFS), the caller's stays in effect;
  # `|| :` keeps that from ending a set -e caller.
  local IFS=$' \t\n' 2>/dev/null || :
  local focus="$1"
  local repo="${2:-.}"
  local token left right op candidate left_rc right_rc left_oid right_oid
  local restore_f=0
  local matched_range=""
  local matched_oids=""
  local matched_op="" matched_left="" matched_right="" pin mb mb_rc
  local accepted=""
  local seen known
  local probe_count=0
  case "$-" in *f*) restore_f=1 ;; esac
  set -f
  for token in $focus; do
    case "$token" in
      *...*)
        op="..."
        left="${token%%...*}"
        right="${token#*...}"
        ;;
      *..*)
        op=".."
        left="${token%%..*}"
        right="${token#*..}"
        ;;
      *) continue ;;
    esac
    left="${left#[(\"\'\`]}"
    left="${left#[(\"\'\`]}"
    right="${right%[.,;:)\"\'\`]}"
    right="${right%[.,;:)\"\'\`]}"
    right="${right%[.,;:)\"\'\`]}"
    case "$left" in -*|""|*[!A-Za-z0-9_.~^/-]*) continue ;; esac
    case "$right" in -*|""|*[!A-Za-z0-9_.~^/-]*) continue ;; esac
    candidate="${left}${op}${right}"
    # Repeated mentions of an accepted spelling need no new Git probes. Plain
    # string comparison: a case pattern would follow nocasematch.
    known=0
    for seen in $accepted; do
      if [ "$seen" = "$candidate" ]; then known=1; break; fi
    done
    [ "$known" = 1 ] && continue
    probe_count=$((probe_count + 1))
    if [ "$probe_count" -gt 4 ]; then
      [ "$restore_f" = 1 ] || set +f
      return 1
    fi
    left_rc=0
    right_rc=0
    left_oid=""
    right_oid=""
    left_oid="$(dev_trio_git_bounded "$repo" rev-parse --verify --quiet "$left^{commit}" 2>/dev/null)" || left_rc=$?
    if [ "$left_rc" -eq 0 ]; then
      right_oid="$(dev_trio_git_bounded "$repo" rev-parse --verify --quiet "$right^{commit}" 2>/dev/null)" || right_rc=$?
    fi
    if [ "$left_rc" -eq 124 ] || [ "$right_rc" -eq 124 ]; then
      # A timed-out probe is not "no range"; the caller records a timeout.
      [ "$restore_f" = 1 ] || set +f
      return 124
    fi
    if [ "$left_rc" -gt 1 ] || [ "$right_rc" -gt 1 ]; then
      [ "$restore_f" = 1 ] || set +f
      return 3
    fi
    if [ "$left_rc" -eq 0 ] && [ "$right_rc" -eq 0 ]; then
      if [ -n "$matched_oids" ] && [ "$matched_oids" != "${left_oid}${op}${right_oid}" ]; then
        # A second, different range: ambiguous, do not precompute a snapshot.
        [ "$restore_f" = 1 ] || set +f
        return 1
      fi
      if [ -z "$matched_oids" ]; then
        matched_range="$candidate"
        matched_oids="${left_oid}${op}${right_oid}"
        # Saved here: the loop variables end up holding the last candidate
        # probed, which may be a later one that failed verification.
        matched_op="$op"
        matched_left="$left_oid"
        matched_right="$right_oid"
      fi
      accepted="$accepted $candidate"
    fi
  done
  [ "$restore_f" = 1 ] || set +f
  [ -n "$matched_range" ] || return 1
  if [ "$matched_op" = "..." ]; then
    mb_rc=0
    mb="$(dev_trio_git_bounded "$repo" merge-base "$matched_left" "$matched_right" 2>/dev/null)" || mb_rc=$?
    [ "$mb_rc" -eq 124 ] && return 124
    # rc 1 is "no merge base"; like any other failure, there is no diff to take.
    [ "$mb_rc" -eq 0 ] || return 3
    case "$mb" in
      *[!0-9a-f]*|"") return 3 ;;
    esac
    [ "${#mb}" -eq "${#matched_right}" ] || return 3
    pin="${mb}..${matched_right}"
  else
    pin="${matched_left}..${matched_right}"
  fi
  printf '%s\n%s\n' "$pin" "$matched_range"
  return 0
}

# The deadline for the whole snapshot block (#138): CLOCK_MONOTONIC now plus
# DEV_TRIO_SNAPSHOT_TIMEOUT seconds (default 30; an invalid or non-positive
# value means 30). The clock is system-wide, so every later process in the
# block compares against the same value. Prints nothing when python3 fails.
dev_trio_snapshot_deadline() {
  python3 -I -c '
import math, os, time
try:
    budget = float(os.environ.get("DEV_TRIO_SNAPSHOT_TIMEOUT", "30"))
except ValueError:
    budget = 30.0
if not math.isfinite(budget) or budget <= 0:
    budget = 30.0
print(repr(time.clock_gettime(time.CLOCK_MONOTONIC) + budget))
' 2>/dev/null
}

# Succeeds only while DEV_TRIO_SNAPSHOT_DEADLINE is set and still ahead. Any
# failure to tell counts as passed, so a snapshot is never injected on a guess.
dev_trio_snapshot_in_time() {
  [ -n "${DEV_TRIO_SNAPSHOT_DEADLINE:-}" ] || return 1
  python3 -I -c '
import sys, time
sys.exit(0 if time.clock_gettime(time.CLOCK_MONOTONIC) < float(sys.argv[1]) else 1)
' "$DEV_TRIO_SNAPSHOT_DEADLINE" 2>/dev/null
}

# Invoke python workspace snapshot helper. For a range, target is the pin from
# dev_trio_extract_git_range and the optional label is its spelling.
dev_trio_workspace_snapshot() {
  local repo="$1" scope="$2" target="$3" budget="$4" log_dir="$5" label="${6:-}"
  local plugin_root
  plugin_root="$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
  python3 -I "$plugin_root/lib/workspace_snapshot.py" "$repo" "$scope" "$target" "$budget" "${log_dir:-}" "$label" 2>/dev/null
}
