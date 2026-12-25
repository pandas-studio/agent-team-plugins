# shellcheck shell=bash
# Sourced by the shell smokes before they use git: `git -C <fixture>` does not
# override an exported GIT_DIR, so fixtures would commit to the repository it
# names (#477). These are the names `git rev-parse --local-env-vars` prints,
# written out because a lookup that fails or splits wrongly would leave GIT_DIR
# exported. test_git_isolation.py compares them with git's list and with the
# copies in spec-trio/tests/smoke-pr5.sh and the ralph-trio and spec-trio
# doctors, which cannot source this file from an installed plugin.
unset GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_CONFIG GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT \
  GIT_OBJECT_DIRECTORY GIT_DIR GIT_WORK_TREE GIT_IMPLICIT_WORK_TREE GIT_GRAFT_FILE \
  GIT_INDEX_FILE GIT_NO_REPLACE_OBJECTS GIT_REPLACE_REF_BASE GIT_PREFIX GIT_SHALLOW_FILE \
  GIT_COMMON_DIR || exit 1
