import unittest

from agentbox import box_setup

CONFIG = {
    "region": "ap-northeast-1",
    "proxy_url": "http://10.0.0.10:8080",
    "queue_prefix": "agentbox-s",
    "outbox_url": "https://sqs.ap-northeast-1.amazonaws.com/000000000000/agentbox-outbox.fifo",
    "ca_parameter": "/agentbox/proxy-ca",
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
