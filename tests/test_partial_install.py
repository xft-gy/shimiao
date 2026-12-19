"""An incomplete installation must not start scheduled network work."""

import os
import unittest
from unittest.mock import patch

import server
import test_auto_plan as plan


class PartialSetup(unittest.TestCase):
    def setUp(self):
        self.fx = plan.AutoPlanTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)

    def test_partial_setup_does_not_resume_existing_plan(self):
        for key in ("sync", "asr"):
            with (
                self.subTest(key=key),
                patch.dict(os.environ, SHIMIAO_SETUP_MISSING=key + ",unknown"),
            ):
                server.shelf["auto"] = dict(enabled=True, speech=True)
                server.refresh()
                self.assertFalse(server.view["features"][key])
                self.assertEqual(server.view["features"]["setupMissing"], [key])
                server.schedule_once()
                self.fx.wait_job()
                self.fx.sync.assert_not_called()
                self.assertTrue(server.view["auto"]["paused"])

    def test_search_failure_does_not_block_listing(self):
        with (
            patch.dict(os.environ, SHIMIAO_SETUP_MISSING="search"),
            patch.object(server.search_engine, "prepare") as build,
        ):
            server.refresh()
            self.assertTrue(server.view["features"]["sync"])
            self.fx.configure()
            self.fx.sync.assert_called_once()
            build.assert_not_called()
            self.assertFalse(server.view["auto"]["paused"])
