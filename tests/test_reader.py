"""Offline unit tests: no Telegram network or Home Assistant required."""
import asyncio
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

# Do not require the actual Telethon package for offline tests.
telethon = types.ModuleType('telethon')
telethon.TelegramClient = object
telethon_errors = types.ModuleType('telethon.errors')
telethon_errors.SessionPasswordNeededError = type('SessionPasswordNeededError', (Exception,), {})
sys.modules.setdefault('telethon', telethon)
sys.modules.setdefault('telethon.errors', telethon_errors)
# The app does require aiohttp; in automated offline lint environments that
# don't have it, use a minimal module stub to test the isolated collector.
try:
    from aiohttp import web  # noqa
except ImportError:
    aiohttp = types.ModuleType('aiohttp')
    aiohttp.web = types.SimpleNamespace(
        HTTPConflict=type('HTTPConflict', (Exception,), {}),
        HTTPBadRequest=type('HTTPBadRequest', (Exception,), {}),
    )
    sys.modules['aiohttp'] = aiohttp
spec = importlib.util.spec_from_file_location('telegram_reader', Path(__file__).parents[1] / 'telegram_news' / 'app.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class FakeMessage:
    def __init__(self, msg_id, body, age=timedelta(minutes=5)):
        self.id = msg_id
        self.message = body
        self.date = datetime.now(timezone.utc) - age


class FakeClient:
    def __init__(self, messages):
        self.messages = messages

    async def get_entity(self, name):
        if name not in self.messages:
            raise ValueError('Channel inaccessible')
        return name

    async def get_messages(self, entity, limit=1, offset_date=None):
        # Newest first; offset_date (exclusive) keeps only older messages.
        entries = [m for m in self.messages[entity]
                   if offset_date is None or m.date < offset_date]
        return entries[-limit:][::-1]

    async def iter_messages(self, entity, min_id=0, reverse=False, limit=None):
        items = [msg for msg in self.messages[entity] if msg.id > min_id]
        if not reverse:
            items.reverse()
        for msg in items[:limit]:
            yield msg


class TestReader(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        path = Path(self.temp.name)
        for attr, filename in [('DATA', None), ('OPTIONS', 'options.json'), ('STATE', 'state.json'), ('PENDING', 'pending.json'), ('TOKEN', 'api_token'), ('CSRF', 'csrf_token')]:
            setattr(module, attr, path if filename is None else path / filename)
        module.OPTIONS.write_text(json.dumps({'api_id': 123, 'api_hash': 'example',
             'channels': ['FotrosResistancee', 'Middle_East_Spectator'],
             'max_posts_per_channel': 2, 'max_chars_per_post': 800,
             'briefing_word_limit': 65, 'deduplicate_stories': True}))
        self.collector = module.Collector()
        # Message IDs rise with date, as in real channels.
        self.fake = FakeClient({'FotrosResistancee': [FakeMessage(10, 'initial', timedelta(days=60))],
                                'Middle_East_Spectator': [FakeMessage(90, 'initial', timedelta(days=60))]})
        self.collector.client = self.fake
        self.collector.authorized = AsyncMock(return_value=True)

    async def asyncTearDown(self):
        self.temp.cleanup()

    async def test_initial_skips_history_then_batches_and_commits(self):
        self.assertEqual((await self.collector.prepare())['status'], 'initialized')
        self.assertEqual(module.load_json(module.STATE)['ids'], {'FotrosResistancee': 10, 'Middle_East_Spectator': 90})
        self.fake.messages['FotrosResistancee'] += [FakeMessage(11, 'a'), FakeMessage(12, 'b'), FakeMessage(13, 'c')]
        self.fake.messages['Middle_East_Spectator'] += [FakeMessage(91, 'd')]
        pending = await self.collector.prepare()
        self.assertEqual(pending['status'], 'ready')
        self.assertEqual(pending['post_count'], 3)
        self.assertTrue(pending['more_may_remain'])
        self.assertEqual(pending['next_ids']['FotrosResistancee'], 12)
        self.assertEqual(pending['briefing_word_limit'], 65)
        self.assertTrue(pending['deduplicate_stories'])
        # Until commit, offsets remain unchanged; preparing twice does not drop items.
        self.assertEqual((await self.collector.prepare())['batch_id'], pending['batch_id'])
        self.assertEqual(module.load_json(module.STATE)['ids']['FotrosResistancee'], 10)
        await self.collector.commit(pending['batch_id'], 'Briefing one')
        self.assertEqual(module.load_json(module.STATE)['ids']['FotrosResistancee'], 12)
        more = await self.collector.prepare()
        self.assertEqual(more['post_count'], 1)
        self.assertEqual(more['next_ids']['FotrosResistancee'], 13)

    async def test_added_channel_skips_history_without_resetting_other_sources(self):
        await self.collector.prepare()
        self.fake.messages['AddedChannel'] = [FakeMessage(900, 'old')]
        self.collector.channels = ('FotrosResistancee', 'Middle_East_Spectator', 'AddedChannel')
        changed = await self.collector.prepare()
        self.assertEqual(changed['status'], 'channels_updated')
        self.assertEqual(module.load_json(module.STATE)['ids'], {
            'FotrosResistancee': 10, 'Middle_East_Spectator': 90, 'AddedChannel': 900})
        self.fake.messages['AddedChannel'].append(FakeMessage(901, 'new'))
        nxt = await self.collector.prepare()
        self.assertEqual(nxt['status'], 'ready')
        self.assertIn('new', nxt['posts_text'])
        self.assertNotIn('old', nxt['posts_text'])

    async def test_backlog_older_than_window_is_skipped(self):
        await self.collector.prepare()
        old = timedelta(days=30)
        self.fake.messages['FotrosResistancee'] += [
            FakeMessage(11, 'stale one', old), FakeMessage(12, 'stale two', old),
            FakeMessage(13, 'stale three', old), FakeMessage(14, 'fresh one')]
        self.fake.messages['Middle_East_Spectator'] += [FakeMessage(91, 'stale four', old)]
        batch = await self.collector.prepare()
        self.assertEqual(batch['status'], 'ready')
        self.assertEqual(batch['post_count'], 1)
        self.assertIn('fresh one', batch['posts_text'])
        self.assertNotIn('stale', batch['posts_text'])
        self.assertFalse(batch['more_may_remain'])
        # Skipped posts are marked read on commit, including a channel with no fresh posts.
        self.assertEqual(batch['next_ids'], {'FotrosResistancee': 14, 'Middle_East_Spectator': 91})
        await self.collector.commit(batch['batch_id'], 'Fresh briefing')
        self.assertEqual((await self.collector.prepare())['status'], 'no_new')

    async def test_window_is_configurable(self):
        await self.collector.prepare()
        self.collector.max_age = timedelta(hours=72)
        self.fake.messages['FotrosResistancee'] += [
            FakeMessage(11, 'four days old', timedelta(days=4)),
            FakeMessage(12, 'two days old', timedelta(days=2))]
        batch = await self.collector.prepare()
        self.assertIn('two days old', batch['posts_text'])
        self.assertNotIn('four days old', batch['posts_text'])

    async def test_stale_pending_batch_is_rebuilt(self):
        await self.collector.prepare()
        self.fake.messages['FotrosResistancee'].append(FakeMessage(11, 'current'))
        module.atomic_json(module.PENDING, {'batch_id': 'old', 'posts_text': 'ancient',
                                            'post_count': 1, 'more_may_remain': False,
                                            'next_ids': {'FotrosResistancee': 999,
                                                         'Middle_East_Spectator': 999}})
        batch = await self.collector.prepare()
        self.assertNotEqual(batch['batch_id'], 'old')
        self.assertIn('current', batch['posts_text'])
        # A freshly staged batch is still reused on retry.
        self.assertEqual((await self.collector.prepare())['batch_id'], batch['batch_id'])

    async def test_size_cap_keeps_overflow_unread_instead_of_failing(self):
        await self.collector.prepare()
        self.collector.per_channel_limit = 10
        self.fake.messages['FotrosResistancee'] += [FakeMessage(i, 'x' * 700) for i in range(11, 16)]
        original = module.TOTAL_LIMIT
        module.TOTAL_LIMIT = 2000
        try:
            batch = await self.collector.prepare()
        finally:
            module.TOTAL_LIMIT = original
        self.assertEqual(batch['status'], 'ready')
        self.assertTrue(batch['more_may_remain'])
        self.assertEqual(batch['post_count'], 2)
        self.assertEqual(batch['next_ids']['FotrosResistancee'], 12)
        await self.collector.commit(batch['batch_id'], 'Partial briefing')
        nxt = await self.collector.prepare()
        self.assertEqual(nxt['next_ids']['FotrosResistancee'], 15)

    async def test_invalid_urls_rejected(self):
        for value in (['https://evil.example/a'], ['https://t.me/s/a/9'], ['http://t.me/mynews'], [123], ['..'], [''], ['valid_name', '  https://other.site/a']):
            with self.subTest(value=value), self.assertRaises(ValueError):
                module.normalized_channels(value)
        self.assertEqual(module.normalized_channels(['@FotrosResistancee', 'https://t.me/s/Middle_East_Spectator/', 'fotrosresistancee']),
                         ('FotrosResistancee', 'Middle_East_Spectator'))


if __name__ == '__main__':
    unittest.main()
