#!/usr/bin/env bash
# run-lifecycle.sh — the run lifecycle ask-reviewer.sh and ask-researcher.sh
# share (#152): artifact paths, the private raw log on fd 8 and its reader on
# fd 7, the manifest, run metadata, latest-* links, the END marker and the
# EXIT-trap backstop. Prompt building, the model call and what a wrapper makes
# of the outcome stay in the wrapper.
#
# Definitions, plus emptying the four timing marks (RUN_MODEL_STARTED,
# RUN_MODEL_T0, RUN_MODEL_RETURNED, RUN_MODEL_T1) and RUNSTATE_TMP; sourcing
# runs no command.
# The caller sets RUN_TAG (its name
# without .sh, which prefixes every message) and the LOG_DIR, TEAM and PM_HOST
# it already resolves. Values that differ by role come in as arguments. The
# helpers set the wrapper's own globals — TS, LOG, FINAL, AGY_CLI_LOG,
# LATEST_TMP, LATEST_TMP_TARGET, LATEST_TMP_WAS_FREE, RUNSTATE_LOG — plus
# RUN_OFFSET, and use fds 7, 8 and 9 the way the wrappers always have.
#
# errexit: a function called from `if`, `!`, `&&` or `||` runs with errexit
# suppressed inside it, on Bash 3.2 and 5 alike. So each helper is one of
#   aborting    — called as a plain statement only; its commands keep the
#                 exact shapes of the inline code they replaced, so errexit
#                 fires on the same commands it always did.
#   predicate   — called only as a condition; every fallible command is
#                 guarded and the status is the answer.
#   best-effort — a failure is reported and the status is 0, so a plain call
#                 cannot trip errexit and skip what follows it.
# Requires Bash 3.2, the host.sh, manifest.sh, runstate.sh and registry.sh
# helpers.

# run_paths CHANNEL CLI_LOG_TAG WORKSPACE — aborting. Names this run's
# artifacts, once per run in the prepared LOG_DIR. CHANNEL is the role's log
# stream (reviewer, researcher), never the model that fills it; CLI_LOG_TAG
# only names agy's own per-run log. The PID suffix avoids log and manifest
# collisions when two runs start within the same second (BSD `date` has no
# sub-second precision). FINAL is the answer as its own artifact: a reader
# must never have to find it inside the transcript, where the model's output
# can quote the wrapper's framing. With a WORKSPACE (a workspace-aware model,
# the built-in agy), AGY_CLI_LOG pins agy's own per-run log so its
# conversation id — and through it a denied tool — can be found after the run.
# It stays in agy's log directory: it holds the user's whole allow list, so it
# is never copied here. dev_trio_agy_cli_log creates that file, so a caller
# that refuses a run on its own inputs does so before calling this. When agy's
# log directory cannot take it (a host sandbox, #193), AGY_CLI_LOG_TAG asks
# run_agy_log_fallback for a private temporary one.
run_paths() {
  TS="$(date +%Y%m%d-%H%M%S)-$$"
  LOG="$LOG_DIR/$1-$TS.log"
  FINAL="$LOG_DIR/$1-$TS.final.md"
  AGY_CLI_LOG_TMPDIR=""
  AGY_CLI_LOG_TAG=""
  [ -n "$3" ] || return 0
  AGY_CLI_LOG="$(dev_trio_agy_cli_log "$2-$TS")"
  [ -n "$AGY_CLI_LOG" ] || AGY_CLI_LOG_TAG="$2-$TS"
}

# run_agy_log_fallback — best-effort; called right after run_install_traps, so
# the EXIT trap already owns whatever it allocates. The directory arrives in one
# assignment, the only value run_cleanup needs to remove it: a signal handled
# after that assignment cleans it up, and one during the allocation is handled
# by the helper's own traps. Which helper produced the log marks the fallback,
# never its path: a TMPDIR inside agy home is still a fallback. A signal sent
# to the wrapper alone waits for the handover, because run_install_traps traps
# INT, TERM and HUP.
run_agy_log_fallback() {
  [ -n "${AGY_CLI_LOG_TAG:-}" ] || return 0
  AGY_CLI_LOG_TMPDIR="$(dev_trio_agy_cli_log_private "$AGY_CLI_LOG_TAG")" || AGY_CLI_LOG_TMPDIR=""
  [ -n "$AGY_CLI_LOG_TMPDIR" ] || return 0
  AGY_CLI_LOG="$AGY_CLI_LOG_TMPDIR/cli-dev-trio-$AGY_CLI_LOG_TAG.log"
  printf "[%s] could not create agy's per-run log under %s/log; using a private temporary file, removed when this run ends. If agy cannot write its home, its denial records are missing too.\n" \
    "$RUN_TAG" "$(dev_trio_agy_home)" >&2 || true
  return 0
}

# run_clock — best-effort. Prints the current epoch second, or nothing when
# `date` fails. The timing clock is the epoch, not Bash's SECONDS: SECONDS is
# a variable the caller controls (it is inherited, so SECONDS=-100 starts the
# count at -100, and a BASH_ENV can unset it), and the epoch is not.
# It is a wall clock: a step of the system clock during a run shifts a value,
# and one that goes negative is published as null. A failed `date` prints
# nothing, even if it wrote something before failing.
run_clock() {
  local t
  t=$(date +%s 2>/dev/null) || return 0
  printf '%s' "$t"
}

# run_mark_model_start, run_mark_model_returned, run_mark_model_end —
# best-effort. The marks around the wrapper's one registry call. Call them from
# the wrapper's own shell, as plain statements: a mark set in a subshell is
# lost. The baseline is the wrapper's first line, RUN_T0=$(date +%s ...), read
# before this file is sourced.
#   run_mark_model_start     sets RUN_MODEL_STARTED and reads the clock. It runs
#                            `date`, so it goes before the wrapper's
#                            signal-recording traps: a signal during it then
#                            ends the run before the model is launched.
#   run_mark_model_returned  sets RUN_MODEL_RETURNED, with no command: the
#                            statement right after RC=$?.
#   run_mark_model_end       reads the clock, after the transcript's end offset
#                            is sampled, so its `date` does not delay the cutoff.
# The two flags say how far the run got whatever the clock readings were.
run_mark_model_start() { RUN_MODEL_STARTED=1; RUN_MODEL_T0=$(run_clock); return 0; }
run_mark_model_returned() { RUN_MODEL_RETURNED=1; return 0; }
run_mark_model_end() { RUN_MODEL_T1=$(run_clock); return 0; }
# The marks start empty however the wrapper was called: an inherited value
# would be read as this run's mark.
RUN_MODEL_STARTED=""
RUN_MODEL_T0=""
RUN_MODEL_RETURNED=""
RUN_MODEL_T1=""
# run_cleanup removes RUNSTATE_TMP (#427). runstate.sh empties it too; emptied
# here as well, so a caller that sources this file alone never has an
# inherited path removed.
RUNSTATE_TMP=""

# _run_count VALUE — predicate: VALUE is a clock reading run_timing may do
# arithmetic on, digits with no leading zero. A failed `date` leaves it empty,
# and $(( )) fails on anything but a number (08 is "value too great for
# base"); Bash then drops the rest of the line it is on, in the EXIT trap the
# completion. It guards every operand.
_run_count() {
  case "$1" in
    0) return 0 ;;
    '' | 0* | *[!0-9]*) return 1 ;;
  esac
  return 0
}

# run_timing — best-effort. Fills RUN_TIMING with the runstate_complete
# arguments for completion.timing, from the marks that exist now. It does not
# ask how the run ended. A run that never started the call gives nothing. Then
# each value stands alone, from the two readings it needs:
#   pre_model_s   RUN_T0 to the start reading
#   model_s       the start reading to the end reading once the call returned,
#                 to now while it is still running
#   post_model_s  the end reading to now, once the call returned
# A value whose readings are missing or are not numbers is left out, and
# runstate_complete publishes it as null. Expand the result as "${RUN_TIMING[@]}"
# behind a ${#RUN_TIMING[@]} check: Bash 3.2 under `set -u` refuses that
# expansion of an empty array, and the ${RUN_TIMING[@]+...} form that it does
# accept joins the values into one word when the caller's IFS is empty (#450).
run_timing() {
  local now t0="${RUN_T0:-}" m0="${RUN_MODEL_T0:-}" m1="${RUN_MODEL_T1:-}"
  RUN_TIMING=()
  [ -n "${RUN_MODEL_STARTED:-}" ] || return 0
  now=$(run_clock)
  if _run_count "$t0" && _run_count "$m0"; then
    _run_add_timing "pre_model_s=$((m0 - t0))"
  fi
  if [ -n "${RUN_MODEL_RETURNED:-}" ]; then
    if _run_count "$m0" && _run_count "$m1"; then
      _run_add_timing "model_s=$((m1 - m0))"
    fi
    if _run_count "$m1" && _run_count "$now"; then
      _run_add_timing "post_model_s=$((now - m1))"
    fi
  elif _run_count "$m0" && _run_count "$now"; then
    _run_add_timing "model_s=$((now - m0))"
  fi
  return 0
}
_run_add_timing() { RUN_TIMING+=("$1"); }

# run_cleanup — best-effort; the EXIT trap. Its first command captures the
# status the shell is exiting with. Apart from the one removal below, the
# completion backstop runs first: a run
# whose completion is never published would read as live forever on the
# dashboard, and a failing cleanup step must not take the handler down before
# it records one. It is a no-op once a real completion has been published, and
# it checks that before reading the clock: after a published completion the
# trap runs as little as it can, because a signal that lands during a command
# here can still change the status the caller sees.
# One removal comes before the backstop: a run.json temporary a signal left
# between mktemp and the rename (#427). The backstop's own publish would put
# its temporary in RUNSTATE_TMP and lose that name. The removal is best-effort:
# a failed rm cannot end the handler.
# The caller defines run_cleanup_files, which removes its temporaries in its
# own order (run_remove_latest_tmp included) and returns 0.
run_cleanup() {
  _cleanup_rc=$?
  [ -z "${RUNSTATE_TMP:-}" ] || rm -f "$RUNSTATE_TMP" 2>/dev/null || true
  RUNSTATE_TMP=""
  if [ -n "$RUNSTATE_LOG" ] && ! runstate_published "$RUNSTATE_LOG" 2>/dev/null; then
    run_timing
    if [ "${#RUN_TIMING[@]}" -gt 0 ]; then
      runstate_complete "$RUNSTATE_LOG" exit_code="$_cleanup_rc" reason=aborted \
        "${RUN_TIMING[@]}" 2>/dev/null || true
    else
      runstate_complete "$RUNSTATE_LOG" exit_code="$_cleanup_rc" reason=aborted \
        2>/dev/null || true
    fi
  fi
  run_cleanup_files
  [ -z "${AGY_CLI_LOG_TMPDIR:-}" ] || rm -rf "$AGY_CLI_LOG_TMPDIR" 2>/dev/null || true
  manifest_cleanup || true
}

# run_install_traps — aborting. RUNSTATE_LOG, and every variable the caller's
# run_cleanup_files reads, must be set first: one not yet set holds whatever the
# caller's environment had under that name, and the cleanup would remove it.
# INT, TERM and HUP are all trapped: while Bash waits for a foreground external
# command (or a command substitution), it runs a trap only once that command
# returns; inside a shell function it can run one between the function's own
# commands. A HUP left at its default and sent to the wrapper alone ran the
# EXIT cleanup at once, while the foreground command could still be creating
# what the cleanup removes (#382, measured on Bash 3.2, 4.4, 5.2 and 5.3). A
# signal ignored on entry (nohup) stays ignored: a non-interactive Bash does not
# let a trap replace it.
# Known limit (#428): a signal sent to the whole process group reaches a
# running mktemp too. When it kills mktemp after the file was created and
# before its name was printed, `$(mktemp …)` yields nothing, no variable names
# the file, and no cleanup can remove it. This holds for every temporary a
# cleanup is meant to remove and whose name comes from mktemp, whichever trap
# owns it: these traps (the manifest and run.json temporaries, the reviewer's
# transcript, result and denial files) or a subshell's own (the registry answer
# file, the research snapshot). A signal sent to the wrapper alone is handled
# once mktemp has returned; it is covered only where mktemp's output is
# assigned straight to the variable a cleanup reads. The latest-* links are
# staged with ln under a name set beforehand, not with mktemp, and are not
# affected.
run_install_traps() {
  trap run_cleanup EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  trap 'exit 129' HUP
}

# run_open_log — aborting; exits 2 on refusal. Opens LOG on fd 8 as a new
# private regular file. An existing path is refused before opening (including
# nonregular files that Bash noclobber permits), then the descriptor is
# verified before anything is written to it.
run_open_log() {
  local log_uid log_umask
  if [ -e "$LOG" ] || [ -L "$LOG" ]; then
    echo "[$RUN_TAG] raw log path already exists: $LOG" >&2
    exit 2
  fi
  log_uid=$(id -u) || exit 2
  log_umask=$(umask)
  umask 077
  set -C
  if ! exec 8>"$LOG"; then
    set +C
    umask "$log_umask"
    exit 2
  fi
  set +C
  umask "$log_umask"
  if ! dev_trio_new_log_fd_is_private "$LOG" 8 "$log_uid"; then
    echo "[$RUN_TAG] raw log is not a new private regular file: $LOG" >&2
    exec 8>&-
    exit 2
  fi
}

# run_write_header MODEL — aborting. The log header, framed the same for both
# roles; the caller's run_header_body writes the role-specific lines between.
# The last line is the marker registry_extract_response keys on.
run_write_header() {
  {
    echo "=== $RUN_TAG.sh @ $TS ==="
    run_header_body
    [ -z "${AGY_CLI_LOG_TMPDIR:-}" ] || echo "=== AGY LOG: private temporary fallback ==="
    echo "=== PM HOST: $PM_HOST ==="
    echo "=== MODEL: $1 ==="
    echo "=== RESPONSE ==="
  } >&8
}

# run_begin_metadata CHANNEL VARIANT ROLE MODEL FINAL_SOURCE [ARG...] — best-effort.
# Structured run metadata for the dashboard, published before the latest-*
# links so a reader that follows a link always finds a described run rather
# than a bare log it would have to parse. Values the dashboard renders come
# from here, never from the log body, which carries untrusted text. ARGs are
# the caller's own runstate_begin arguments (result_path, input*=), passed in
# the order the inputs are to be recorded. A sidecar that cannot be written
# never changes the run's outcome.
#
# FINAL_SOURCE is the capture mode the run itself decided and will launch with,
# `native` or `stdout`; any other value is recorded as "none". It is never read
# from the registry here: a read of its own could disagree with the run's
# decision when the models config changes in between (#334).
#
# RUNSTATE_LOG names the log before runstate_begin runs, because the EXIT trap
# completes the run.json only when it knows the path: set after the call, a
# signal handled once the rename had published the file, before the assignment,
# left a run.json with completion null, which reads as a run still going
# (#426). A signal before the rename finds no file there (unless one already
# existed), and the trap's completion then fails silently. A failed publish
# empties RUNSTATE_LOG again, so the wrapper's own completion is skipped as
# before. Its diagnostic is best-effort as well: with stderr closed the echo
# fails, and the function still returns 0 to a set -e caller (#462). A stderr
# that is open but fails the write is not covered: a broken pipe ends the shell
# with SIGPIPE unless it is ignored, and bash 3.2 can then put the text on
# stdout.
run_begin_metadata() {
  local channel="$1" variant="$2" role="$3" model="$4" final_source="$5" nested
  shift 5
  case "$final_source" in native|stdout) ;; *) final_source=none ;; esac
  if manifest_is_nested; then
    nested=true
  else
    nested=false
  fi
  RUNSTATE_LOG="$LOG"
  if ! runstate_begin "$LOG" channel="$channel" wrapper="$RUN_TAG.sh" \
       variant="$variant" team="$TEAM" run_stem="$channel-$TS" \
       started_display="$TS" pid="$$" role="$role" model="$model" \
       pm_host="$PM_HOST" final_path="$FINAL" final_source="$final_source" \
       nested="$nested" "$@"; then
    RUNSTATE_LOG=""
    echo "[$RUN_TAG] run metadata unavailable; the dashboard will show this run as legacy" >&2 || true
  fi
  return 0
}

# run_publish_latest CHANNEL MODEL — aborting. ln -sfn unlinks then creates
# and can fail under concurrent dispatch, so a unique sibling link is renamed
# over each latest-* link instead; readers see either complete target. Only the
# role's own links are published: latest-codex.* / latest-agy.* left by a
# wrapper from before the role names are not touched and keep naming the last
# run published then. LATEST_TMP names the temporary link, LATEST_TMP_TARGET
# the text this run gives it, and LATEST_TMP_WAS_FREE is 1 when nothing sat at
# that name just before this run's ln. The EXIT trap (run_remove_latest_tmp)
# removes LATEST_TMP only when both hold: the name was free, and it is now a
# symbolic link with exactly that text. So an entry that was there before is
# left in place (#352). The flag is set before ln, not after it: a signal
# that arrives during ln is handled when ln returns, before the next command,
# and the link it made must still go. An entry with that exact text that
# appears between the check and ln is not told apart.
run_publish_latest() {
  LATEST_TMP="$LOG_DIR/.latest-$1-$TS"
  _run_publish_link "$1-$TS.log" "$LOG_DIR/latest-$1.log"
  _run_publish_link "$1-$TS.final.md" "$LOG_DIR/latest-$1.final.md"
  LATEST_TMP=""
  echo "[$RUN_TAG] running ($2) — monitor: dashboard.sh $1  (raw: tail -F $LOG_DIR/latest-$1.log)" >&2
}

# _run_publish_link TARGET DEST — aborting: a refusal returns 1, which errexit
# turns into the end of the run, as a failed ln or mv always has. Stages a link
# to TARGET at LATEST_TMP and renames it over DEST. ln -s and mv -f both act
# inside a directory, or a link to one, found at their last operand (#377), so
# each step is refused when that is what is there when the run checks:
#   - LATEST_TMP taken by anything: refused before ln, which would otherwise
#     write into a directory there;
#   - LATEST_TMP not a link after ln: a directory made there during ln got the
#     link inside it, which stays; nothing is moved;
#   - DEST a directory or a link to one ([ -d ] follows it): refused before
#     mv; the staged link is the run's own and the EXIT cleanup removes it.
# ln -n keeps ln from following a link to a directory made during it. Each
# check is a separate command from the step it guards, so an entry put there
# in between is not guaranteed to be refused: at DEST (a fixed name; or,
# through a link at DEST whose target is outside LOG_DIR and missing, by
# whoever can write there), at LATEST_TMP before ln, or over the staged link
# before mv. macOS ln and mv have no option that refuses a directory operand.
_run_publish_link() {
  LATEST_TMP_TARGET="$1"
  _run_latest_tmp_free
  if [ -z "$LATEST_TMP_WAS_FREE" ]; then
    printf '[%s] %s already exists; the latest link is not staged there\n' "$RUN_TAG" "$LATEST_TMP" >&2
    return 1
  fi
  ln -sn "$1" "$LATEST_TMP"
  if [ ! -L "$LATEST_TMP" ]; then
    printf '[%s] %s is a directory; the latest link is not published from it\n' "$RUN_TAG" "$LATEST_TMP" >&2
    return 1
  fi
  if [ -d "$2" ]; then
    printf '[%s] %s is a directory; the latest link is not published into it\n' "$RUN_TAG" "$2" >&2
    return 1
  fi
  mv -f "$LATEST_TMP" "$2"
  LATEST_TMP_WAS_FREE=""
}

# _run_latest_tmp_free — sets LATEST_TMP_WAS_FREE to 1 when nothing sits at
# LATEST_TMP, empty otherwise. Status 0 either way.
_run_latest_tmp_free() {
  if [ -e "$LATEST_TMP" ] || [ -L "$LATEST_TMP" ]; then
    LATEST_TMP_WAS_FREE=""
  else
    LATEST_TMP_WAS_FREE=1
  fi
}

# run_remove_latest_tmp — best-effort; for the caller's run_cleanup_files.
# Removes LATEST_TMP only when the name was free before this run's ln
# (LATEST_TMP_WAS_FREE) and it is now a symbolic link whose text is
# LATEST_TMP_TARGET; anything else there is left alone.
run_remove_latest_tmp() {
  local text
  [ "${LATEST_TMP_WAS_FREE:-}" = 1 ] || return 0
  [ -n "${LATEST_TMP:-}" ] && [ -L "$LATEST_TMP" ] || return 0
  # -n and a sentinel: $( ) strips trailing newlines, so a link whose text is
  # LATEST_TMP_TARGET plus a newline would otherwise compare equal.
  text=$(readlink -n "$LATEST_TMP" 2>/dev/null && printf x) || return 0
  text=${text%x}
  [ "$text" = "${LATEST_TMP_TARGET:-}" ] || return 0
  rm -f "$LATEST_TMP" 2>/dev/null || true
}

# run_attach_reader — predicate. Opens LOG for reading on fd 7 and confirms
# that fds 7 and 8 are both still LOG's inode. On success RUN_OFFSET is where
# this run's own output starts (the size of fd 8), or empty when that could
# not be sampled. On failure fd 7 may be open and the caller's fallback
# closes it. Called directly, never through $( ): a subshell would lose fd 7.
run_attach_reader() {
  RUN_OFFSET=""
  exec 7<"$LOG" \
    && dev_trio_fd_matches_path "$LOG" 8 \
    && dev_trio_fd_matches_path "$LOG" 7 || return 1
  RUN_OFFSET="$(dev_trio_fd_size 8)" || RUN_OFFSET=""
}

# run_freeze_range DEST OFFSET END — predicate. Copies bytes [OFFSET, END) of
# the transcript through the held fd 7 into DEST, so a path replaced after
# creation cannot alter what is read. `tail`/`head` both read a regular file
# here, so neither reintroduces a pipe a leaked descendant could hold open.
# True only when DEST holds the whole range.
run_freeze_range() {
  tail -c "+$(($2 + 1))" <&7 \
    | head -c "$(($3 - $2))" > "$1" || true
  [ "$(wc -c < "$1")" -eq "$(($3 - $2))" ]
}

# run_finish_log RC — best-effort. The END marker is framing: the answer, the
# result and the run metadata carry the outcome, so a failed append is
# reported and never replaces it. With ORIGINAL_LOG_FD=9 the transcript went
# elsewhere and fd 9 still holds the original log's inode.
run_finish_log() {
  if [ "$ORIGINAL_LOG_FD" -eq 9 ]; then
    printf '\n=== END (rc=%d) ===\n' "$1" >&9 || \
      echo "[$RUN_TAG] final log append failed; $LOG may be incomplete" >&2 || true
  elif ! printf '\n=== END (rc=%d) ===\n' "$1" >&8; then
    echo "[$RUN_TAG] final log append failed; $LOG may be incomplete" >&2 || true
  fi
}
