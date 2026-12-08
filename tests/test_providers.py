import json
import unittest

from ambient.config import IntelligenceConfig
from ambient.intelligence.providers import (
    LocalProvider,
    OpenAICompatibleProvider,
    ProviderError,
    build_provider,
)


class ProviderTest(unittest.TestCase):
    def test_local_provider_is_always_available(self):
        provider = LocalProvider()
        self.assertTrue(provider.available())
        answer = provider.complete("- categoria: coding\n- app: code", [{"role": "user", "content": "e aí?"}])
        self.assertIn("categoria: coding", answer)
        self.assertIn("e aí?", answer)

    def test_openai_compatible_parses_response(self):
        captured = {}

        def transport(request, timeout):
            captured["url"] = request.full_url
            captured["body"] = json.loads(request.data)
            captured["timeout"] = timeout
            return json.dumps({"choices": [{"message": {"content": " resposta "}}]}).encode()

        provider = OpenAICompatibleProvider(
            base_url="http://127.0.0.1:11434/v1",
            model="llama3.2",
            transport=transport,
        )
        out = provider.complete("sys", [{"role": "user", "content": "hi"}])
        self.assertEqual(out, "resposta")
        self.assertTrue(captured["url"].endswith("/chat/completions"))
        self.assertEqual(captured["body"]["model"], "llama3.2")
        self.assertEqual(captured["body"]["messages"][0]["role"], "system")

    def test_malformed_response_raises(self):
        provider = OpenAICompatibleProvider(
            base_url="http://x/v1", model="m",
            transport=lambda request, timeout: b'{"oops": true}',
        )
        with self.assertRaises(ProviderError):
            provider.complete("s", [{"role": "user", "content": "q"}])

    def test_empty_completion_raises(self):
        provider = OpenAICompatibleProvider(
            base_url="http://x/v1", model="m",
            transport=lambda request, timeout: json.dumps({"choices": [{"message": {"content": "  "}}]}).encode(),
        )
        with self.assertRaises(ProviderError):
            provider.complete("s", [{"role": "user", "content": "q"}])

    def test_build_provider_defaults_to_local(self):
        self.assertEqual(build_provider(IntelligenceConfig()).name, "local")
        remote = build_provider(IntelligenceConfig(provider="openai"))
        self.assertEqual(remote.name, "openai-compatible")

    def test_remote_disabled_blocks_chat(self):
        from ambient.intelligence.engine import IntelligenceEngine
        from ambient.config import ProactiveConfig

        engine = IntelligenceEngine(
            provider=OpenAICompatibleProvider(base_url="http://x/v1", model="m",
                                              transport=lambda r, t: b'{"choices":[{"message":{"content":"hi"}}]}'),
            config=IntelligenceConfig(provider="openai", allow_remote=False),
            proactive=ProactiveConfig(),
        )
        result = engine.chat("oi", None, [])
        self.assertIn("allow_remote", result["error"])
        self.assertTrue(result["answer"])


if __name__ == "__main__":
    unittest.main()
