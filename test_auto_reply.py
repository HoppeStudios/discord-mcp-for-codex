import asyncio
import unittest

import auto_reply
import discord_api


class FakeTypingAPI:
    def __init__(self, error=None):
        self.calls = []
        self.error = error

    def channel_id(self, url):
        return '42'

    def typing(self, channel):
        if self.error:
            raise self.error
        self.calls.append(channel)


class TypingTests(unittest.TestCase):
    def test_typing_repeats_and_stops_when_turn_ends(self):
        states = iter([True, True, False])
        bridge = type('B', (), {'call': lambda self, m, p: {'status': {'isRunning': next(states, False)}}})()
        api = FakeTypingAPI()
        old_i, old_m = auto_reply.TYPING_INTERVAL_SECONDS, auto_reply.TYPING_MAX_SECONDS
        auto_reply.TYPING_INTERVAL_SECONDS, auto_reply.TYPING_MAX_SECONDS = 0.01, 5
        try:
            asyncio.run(auto_reply.keep_typing(None, 'https://discord.com/channels/@me/42', 's',
                                               api_factory=lambda: api, bridge_factory=lambda: bridge))
        finally:
            auto_reply.TYPING_INTERVAL_SECONDS, auto_reply.TYPING_MAX_SECONDS = old_i, old_m
        self.assertGreaterEqual(len(api.calls), 2)
        self.assertEqual(api.calls[0], '42')

    def test_typing_stops_at_cap_while_running(self):
        bridge = type('B', (), {'call': lambda self, m, p: {'status': {'isRunning': True}}})()
        api = FakeTypingAPI()
        old_i, old_m = auto_reply.TYPING_INTERVAL_SECONDS, auto_reply.TYPING_MAX_SECONDS
        auto_reply.TYPING_INTERVAL_SECONDS, auto_reply.TYPING_MAX_SECONDS = 0.01, 0.1
        try:
            asyncio.run(auto_reply.keep_typing(None, 'https://discord.com/channels/@me/42', 's',
                                               api_factory=lambda: api, bridge_factory=lambda: bridge))
        finally:
            auto_reply.TYPING_INTERVAL_SECONDS, auto_reply.TYPING_MAX_SECONDS = old_i, old_m
        self.assertTrue(api.calls)
        self.assertLess(len(api.calls), 200)

    def test_typing_stops_quietly_on_api_error(self):
        api = FakeTypingAPI(error=RuntimeError('discord_http_401'))
        asyncio.run(auto_reply.keep_typing(None, 'https://discord.com/channels/@me/42', 's',
                                           api_factory=lambda: api))
        self.assertEqual(api.calls, [])

    def test_typing_request_path(self):
        api = discord_api.DiscordAPI(None)
        seen = {}
        api.call = lambda method, path, token=None, body=None: seen.update(method=method, path=path)
        api.typing('42')
        self.assertEqual(seen, {'method': 'POST', 'path': '/channels/42/typing'})


if __name__ == '__main__':
    unittest.main()