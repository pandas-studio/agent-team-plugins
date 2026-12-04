"""Fixtures that commit set git up without the developer's config (#315)."""

import os
import unittest
from unittest import mock

# As modules: a TestCase class imported by name would be collected here again.
import test_dev_trio_hosts as dev_hosts
import test_registry_jq_status as jq_status
import test_review_ledger as ledger
import test_trio_models as trio_models

ISOLATED = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


class GitIsolationTests(unittest.TestCase):
    def test_setup_isolates_the_test_process_and_the_environment_it_passes_on(self):
        for cls in (dev_hosts.HostTests, jq_status.ReviewerSnapshotTests,
                    ledger.LedgerCase, trio_models.TrioModelsTest):
            with self.subTest(cls.__name__):
                # The caller's own settings, so an isolated caller proves nothing.
                caller = mock.patch.dict(os.environ, GIT_CONFIG_GLOBAL="caller",
                                         GIT_CONFIG_NOSYSTEM="0")
                caller.start()
                self.addCleanup(caller.stop)
                case = cls()
                self.addCleanup(case.doCleanups)
                case.setUp()
                for env in (os.environ, case.env):
                    self.assertEqual({name: env.get(name) for name in ISOLATED}, ISOLATED)


if __name__ == "__main__":
    unittest.main()
