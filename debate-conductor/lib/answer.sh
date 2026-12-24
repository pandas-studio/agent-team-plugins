#!/usr/bin/env bash
# Debate answers are distinct from CLI diagnostics. Source registry.sh first.
# Native final capture is authoritative; stdout-only adapters must emit only
# answer text on stdout. RAW_LOG, when supplied, is a fresh private debug log,
# created like the role log (debate_open_new_log) and written only through fd 9.
# Return 3 when the model's capture mode cannot be read (nothing is started),
# else the CLI's failure, else 5 for no answer or 6 for capture I/O.
#
# The native path runs the CLI itself rather than calling registry_run_answer,
# and the reason is the model's own exit status. The library reports "the model
# failed" and "the model exited 0 leaving no answer" with the same 5, which is
# right for its callers and wrong here: this side answers a third question --
# whether the capture path itself is malformed (6). Delegating and mapping 5
# back to 6 was measured to overwrite a model that exits 5 with a directory,
# FIFO, dangling link or unreadable file in place (5 -> 6 in four modes).
# What the library cannot be asked for is inspected here, and nothing else is.
debate_run_answer() (
  local model="$1" prompt="$2" raw_log="${3:-}" capture_dir="" final="" rc=0
  local statuses=()
  trap '[ -z "$capture_dir" ] || rm -rf -- "$capture_dir"' EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
  set +e

  case "${DEBATE_RAW_LOG:-0}" in
    0|1) ;;
    *) echo 'debate-answer: unrecognized DEBATE_RAW_LOG value; use 1 to retain raw diagnostics (retention disabled)' >&2 ;;
  esac

  # No raw diagnostics reach the caller, even when debugging is enabled.
  # The raw log is created the way the role log is, on fd 8 (free here: the
  # wrappers call this with 8>&-, and this is a subshell), and then written only
  # through fd 9, never reopened by name (#374). On Linux, `9>>/dev/fd/8` opens
  # the same file again through /proc in append mode, and so does the stdout
  # path's `tee -a /dev/fd/9`: every writer appends. On Darwin both are dups of
  # fd 8 and share its one offset. Either way none of them overwrites another;
  # which of two concurrent writers lands first is not ordered by this.
  if [ -n "$raw_log" ]; then
    if ! debate_open_new_log "$raw_log" "raw log" || ! exec 9>>/dev/fd/8; then
      exec 8>&-
      echo "debate-answer: cannot create raw log: $raw_log" >&2
      exit 6
    fi
    exec 8>&-
  else
    exec 9>/dev/null || exit 6
  fi

  # rc 3 when the capture mode cannot be read: nothing is started (#296). It is
  # read once: registry_run_native also starts nothing (rc 3) when the
  # final_args it loads has no {final}, in the definition or after a config
  # edit since this read (#299).
  # The model gets its streams on fd 9 but not fd 9 itself (`9>&-` after the
  # dups), as it gets no fd 8 (#366): it and what it starts inherit no extra
  # descriptor, only the stderr (and on the native path stdout) given to them.
  if registry_has_final "$model" 2>&9; then
    capture_dir="$(umask 077; mktemp -d "${TMPDIR:-/tmp}/debate-answer.XXXXXX" 2>&9)" || {
      echo 'debate-answer: cannot create final-answer capture' >&2
      exit 6
    }
    final="$capture_dir/final"
    registry_run_native "$model" "$prompt" "$final" >&9 2>&9 9>&-
    rc=$?
    if [ "$rc" -eq 0 ]; then
      if [ ! -e "$final" ] && [ ! -L "$final" ]; then
        rc=5
        printf "debate-answer: model '%s' exited 0 but wrote no final-answer file; check CLI native-capture support and ensure *_CLI wrappers forward all arguments\n" "$model" >&2
      elif [ ! -f "$final" ] || [ ! -r "$final" ]; then
        # Reject FIFOs/devices/directories before grep can block or disclose
        # an internal capture path. A dangling symlink is malformed, not absent.
        rc=6
      else
        # LC_ALL=C: bytes that are not UTF-8 are an answer too (#480). Only ASCII
        # whitespace is whitespace.
        LC_ALL=C grep -q '[^[:space:]]' "$final" 2>/dev/null
        case "$?" in
          0) cat "$final" 2>/dev/null || rc=6 ;;
          1) rc=5 ;;
          *) rc=6 ;;
        esac
      fi
    fi
  else
    case $? in 1) ;; *) rc=3 ;; esac
    if [ "$rc" -ne 0 ]; then
      :
    elif [ -n "$raw_log" ]; then
      registry_run_answer "$model" "$prompt" 2>&9 9>&- | tee -a /dev/fd/9
      statuses=("${PIPESTATUS[@]}")
      rc=${statuses[0]}
      if [ "$rc" -eq 0 ] && [ "${statuses[1]}" -ne 0 ]; then rc=6; fi
    else
      registry_run_answer "$model" "$prompt" 2>&9 9>&-
      rc=$?
    fi
  fi

  if [ "$rc" -ne 0 ]; then
    # The registry's own reason goes to the raw diagnostics, so name rc 3 here:
    # an argv model given a prompt one Linux argument cannot hold is one (#102).
    printf "debate-answer: model '%s' failed (rc=%s; 3=not started: unknown model, bad or unreadable template, or a prompt too large for one argument; 5=no answer; 6=capture failure)\n" "$model" "$rc" >&2
    if [ -n "$raw_log" ]; then
      echo "debate-answer: raw diagnostics: $raw_log" >&2
    else
      echo 'debate-answer: set DEBATE_RAW_LOG=1 to retain raw diagnostics on a new invocation' >&2
    fi
  fi
  exit "$rc"
)

# debate_open_role_log PATH — debate_open_new_log for a role log.
debate_open_role_log() {
  debate_open_new_log "$1" "role log"
}

# debate_open_new_log PATH WHAT — open PATH on fd 8 as a new regular file, created
# under umask 077, and return 0, or say why not on stderr and return 2 (#271). Anything already
# at PATH — a file, a directory, a FIFO, a link, dangling or not — is refused
# and left as it is. The caller writes through fd 8, or a descriptor it opens
# from fd 8, from then on and never reopens PATH by name, so PATH being moved
# or replaced later changes nothing.
# The caller checks the directory first (debate_conductor_prepare_log_dir,
# lib/host.sh, #373): owned by the caller, with no group or other write, under
# ancestors nobody else can replace, and on macOS with no ACL entry that lets
# another user in, inherited ones included. That is what closes noclobber's
# gap: bash stats PATH, refuses a regular file (or a link to one), opens with
# O_EXCL when nothing is there, and opens any other existing entry without
# O_EXCL, so a FIFO put at PATH between the check below and that stat would
# make the open wait. In that directory only the caller or root can put one
# there.
# Who may read the log: umask 077 makes it mode 600 unless a Linux default ACL
# on the directory replaces the umask, which changes no mode bit of the
# directory itself. The new file's group and other bits show what such an ACL
# passed on (its mask caps every named entry), so the check below refuses any
# of them, as dev-trio refuses its new logs; the empty file is left.
# WHAT names the log in the messages ("role log", "raw log").
debate_open_new_log() {
  if [ -e "$1" ] || [ -L "$1" ]; then
    echo "debate: $2 path already exists: $1" >&2
    return 2
  fi
  _debate_create_role_log "$1" || return 2
  # Said apart from the check below, which also refuses it: the file is new
  # and regular, and the cause is in the directory (a default ACL).
  if [ ! -w "$1" ]; then
    exec 8>&-
    echo "debate: $2 was created but its owner cannot write it (a default ACL on the directory?): $1" >&2
    return 2
  fi
  if ! _debate_role_log_fd_is_new "$1"; then
    exec 8>&-
    echo "debate: $2 is not a new private file: $1" >&2
    return 2
  fi
}

# _debate_create_role_log PATH — the open step alone: fd 8 on PATH under
# noclobber and umask 077, the caller's umask and noclobber state restored.
# 2 when bash refuses the open (an existing regular file or link included).
_debate_create_role_log() {
  local saved_umask had_noclobber=0 rc=0
  case $- in *C*) had_noclobber=1 ;; esac
  saved_umask=$(umask)
  umask 077
  set -C
  exec 8>"$1" || rc=2
  [ "$had_noclobber" = 1 ] || set +C
  umask "$saved_umask"
  return "$rc"
}

# _debate_role_log_fd_is_new PATH — 0 when fd 8 is the regular file at PATH,
# owned by the caller, writable by the caller, with no group or other
# permission bit, empty and with one link. The
# write test counts because the wrappers write through /dev/fd/8, which on
# Linux opens the file again and checks its permissions again: a directory's
# default ACL can create the file without owner write (the creating open still
# succeeds), and the header would then fail after the link had moved.
#
# Darwin's /dev/fd reports the devfs node's own mode and device, so there the
# descriptor gives only inode, owner and size, and the link count is read from
# PATH once the inodes match, with the mode; elsewhere the device is part of
# the identity. Each stat record is matched whole against the one value it may
# have (for the mode, any value with no group or other bit), so a
# record of any other shape (a field missing, more than one line) is a
# refusal.
_debate_role_log_fd_is_new() {
  local uid id_re fd_re path_record fd_record expected
  [ ! -L "$1" ] && [ -f "$1" ] && [ -w "$1" ] && [ -f /dev/fd/8 ] || return 1
  uid=$(id -u) || return 1
  case $uid in '' | *[!0-9]*) return 1 ;; esac
  if [ "$(uname -s)" = Darwin ]; then
    id_re='[0-9]+'
    path_record=$(/usr/bin/stat -f '%i %u %l %Lp' -- "$1") || return 1
    fd_record=$(/usr/bin/stat -L -f '%i %u %z' /dev/fd/8) || return 1
  else
    id_re='[0-9]+:[0-9]+'
    path_record=$(stat -c '%d:%i %u %h %a' -- "$1") || return 1
    fd_record=$(stat -L -c '%d:%i %u %s' /dev/fd/8) || return 1
  fi
  fd_re="^($id_re) $uid 0\$"
  [[ $fd_record =~ $fd_re ]] || return 1
  # The mode is octal digits ending in two zeros: no group or other bit.
  expected="${BASH_REMATCH[1]} $uid 1 "
  case $path_record in
    "$expected"[0-7]00 | "$expected"[0-7][0-7]00) return 0 ;;
  esac
  return 1
}
