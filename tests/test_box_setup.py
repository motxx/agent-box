import unittest

from agentbox import box_setup

CONFIG = {
    "region": "ap-northeast-1",
    "proxy_url": "http://10.0.0.10:8080",
    "queue_prefix": "agentbox-s",
    "outbox_url": "https://sqs.ap-northeast-1.amazonaws.com/000000000000/agentbox-outbox.fifo",
}


class BoxSetupTest(unittest.TestCase):
    def test_env_points_everything_at_the_proxy_and_holds_only_the_placeholder(self):
        env = box_setup.render_env(CONFIG, "abc123", "/run/agentbox")
        self.assertEqual(env["AGENTBOX_QUEUE_NAME"], "agentbox-s-abc123.fifo")
        self.assertEqual(env["HTTPS_PROXY"], "http://10.0.0.10:8080")
        self.assertIn("169.254.169.254", env["NO_PROXY"])
        self.assertEqual(env["NODE_EXTRA_CA_CERTS"], "/run/agentbox/proxy-ca.pem")
        self.assertEqual(env["AWS_CA_BUNDLE"], "/run/agentbox/ca-bundle.crt")
        self.assertEqual(env["CLAUDE_CODE_OAUTH_TOKEN"], "agent-box-placeholder")
        self.assertEqual(env["CODEX_ACCESS_TOKEN"], "at-agent-box-placeholder")
        self.assertEqual(env["AWS_ACCESS_KEY_ID"], "agent-box-placeholder")
        self.assertEqual(env["AWS_SECRET_ACCESS_KEY"], "agent-box-placeholder")
        self.assertNotIn("AWS_SESSION_TOKEN", env)

    def test_profiles_hold_only_placeholders_that_name_the_role(self):
        text = box_setup.render_aws_config("ap-northeast-1", ["dev", "prod-readonly"])
        self.assertIn("[profile dev]\nregion = ap-northeast-1\naws_access_key_id = agentbox-dev\n", text)
        self.assertIn("[profile prod-readonly]", text)
        self.assertEqual(text.count("aws_secret_access_key = agent-box-placeholder"), 2)
        self.assertEqual(box_setup.render_aws_config("ap-northeast-1", []), "")
        for bad in ("a b", "x]\n[default", ""):
            with self.assertRaises(ValueError):
                box_setup.render_aws_config("ap-northeast-1", [bad])

    def test_idle_time_comes_from_the_launch_settings(self):
        self.assertNotIn("AGENTBOX_IDLE_SECONDS", box_setup.render_env(CONFIG, "abc123", "/run"))
        env = box_setup.render_env({**CONFIG, "idle_seconds": 300}, "abc123", "/run")
        self.assertEqual(env["AGENTBOX_IDLE_SECONDS"], "300")

    def test_runner_comes_from_the_launch_settings(self):
        self.assertNotIn("AGENTBOX_RUNNER", box_setup.render_env(CONFIG, "abc123", "/run"))
        env = box_setup.render_env({**CONFIG, "runner": "codex"}, "abc123", "/run")
        self.assertEqual(env["AGENTBOX_RUNNER"], "codex")
        with self.assertRaises(ValueError):
            box_setup.render_env({**CONFIG, "runner": "gemini"}, "abc123", "/run")

    def test_env_file_is_plain_key_value_lines(self):
        text = box_setup.format_env_file({"A": "1", "B": "http://x:8080"})
        self.assertEqual(text, "A=1\nB=http://x:8080\n")

    def test_env_file_refuses_values_that_need_quoting(self):
        with self.assertRaises(ValueError):
            box_setup.format_env_file({"A": "x y"})

    def test_invalid_session_name_is_refused(self):
        with self.assertRaises(ValueError):
            box_setup.render_env(CONFIG, "../x", "/run/agentbox")


if __name__ == "__main__":
    unittest.main()
