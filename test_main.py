import asyncio
import json
import os
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

with patch.dict(os.environ, SESSDATA="test"):
    import main


class FanCountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        rooms = {
            room_id: {"uid": room_id + 100, "group": group, "medal": f"牌{room_id}"}
            for room_id, group in enumerate(("vr", "vr", "psp", "vup", None), 1)
        }
        self.store = {}
        self.redis = AsyncMock()
        self.redis.get.side_effect = self.store.get
        self.redis.set.side_effect = self.store.__setitem__
        self.redis.mset.side_effect = self.store.update
        state = patch.multiple(
            main,
            redis_client=self.redis,
            rooms_meta=rooms,
            owner_uid_to_room_id={meta["uid"]: room for room, meta in rooms.items()},
            fans_cache_by_room={},
            guard_cache_by_room={},
            fan_memberships={group: Counter() for group in (*main.FAN_GROUPS, "total")},
            fan_counts={},
        )
        state.start()
        self.addCleanup(state.stop)
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_restore_and_warmup(self):
        self.store[main._fan_counts_key()] = '{"total":999}'
        self.store[main._room_cache_key(1)] = '{"10":1,"20":2}'
        self.store[main._room_cache_key(2)] = '{"10":3}'
        self.store[main._room_cache_key(3)] = "{}"
        await main._restore_cache_from_redis()
        self.assertEqual(
            json.loads(self.store[main._fan_counts_key()]), {"vr": 2, "psp": 0}
        )
        for path in ("/fans/count", "/fans/count?group=total", "/fans/count?group=vup"):
            self.assertEqual((await self.client.get(path)).status_code, 503)
        self.assertEqual((await self.client.get("/fans/count?group=vr")).json(), 2)
        self.assertEqual((await self.client.get("/fans/count?group=psp")).json(), 0)
        self.assertEqual(
            (await self.client.get("/fans/count?group=other")).status_code, 422
        )

        await main._store_room_cache(4, {10: 1, 30: 2}, {})
        expected = {"vr": 2, "psp": 0, "vup": 2, "total": 3}
        self.assertEqual(json.loads(self.store[main._fan_counts_key()]), expected)
        self.assertEqual((await self.client.get("/fans/count")).json(), expected)
        self.assertEqual((await self.client.get("/fans/count?group=total")).text, "3")
        main.rooms_meta[2]["group"] = "psp"
        await main._restore_cache_from_redis()
        self.assertEqual(main.fan_counts, {**expected, "psp": 1})

    async def test_unknown_room_ignores_stale_caches(self):
        room_id = 30655179
        self.store[main._room_cache_key(room_id)] = '{"10":1}'
        self.store[main._room_guard_cache_key(room_id)] = '{"10":3}'
        original = self.store.copy()
        for cached in (False, True):
            with self.subTest(in_memory=cached):
                if cached:
                    main.fans_cache_by_room[room_id] = {10: 1}
                    main.guard_cache_by_room[room_id] = {10: 3}
                response = await self.client.get(f"/fans?room_id={room_id}")
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.json(), {"detail": "未找到该 room_id 对应的房间"})
        self.assertEqual((await self.client.get("/fans?room_id=999")).status_code, 404)
        self.assertEqual((await self.client.get("/fans?uid=999")).status_code, 404)
        self.redis.get.assert_not_awaited()
        self.assertEqual(self.store, original)

    async def test_configured_room_can_still_warm_up_from_redis(self):
        self.assertEqual((await self.client.get("/fans?room_id=1")).status_code, 503)
        self.store[main._room_cache_key(1)] = '{"10":1}'
        self.store[main._room_guard_cache_key(1)] = '{"10":3}'
        response = await self.client.get("/fans?room_id=1")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["uid"], 101)
        self.assertEqual(response.json()["guard_level"], {"10": 3})

    async def test_updates_and_existing_endpoints(self):
        await main._store_room_cache(1, {10: 1, 20: 1}, {10: 3})
        await main._store_room_cache(2, {10: 2}, {})
        await main._store_room_cache(3, {10: 3, 30: 2}, {})
        await main._store_room_cache(4, {30: 1}, {})
        await main._store_room_cache(5, {40: 5}, {})
        self.assertEqual(main.fan_counts, {"vr": 2, "psp": 2, "vup": 1, "total": 3})
        self.assertEqual(
            (await self.client.get("/fans?uid=101")).json()["guard_level"], {"10": 3}
        )
        self.assertEqual(
            (await self.client.get("/search?uid=40")).json()["medal"], {"牌5": 5}
        )
        await main._store_room_cache(1, {20: 5}, {})
        self.assertEqual(main.fan_counts["vr"], 2)
        await main._store_room_cache(2, {}, {})
        self.assertEqual(main.fan_counts, {"vr": 1, "psp": 2, "vup": 1, "total": 3})
        await main._store_room_cache(3, {30: 4}, {})
        self.assertEqual(main.fan_counts, {"vr": 1, "psp": 1, "vup": 1, "total": 2})
        self.assertEqual(
            json.loads(self.store[main._fan_counts_key()]), main.fan_counts
        )

    async def test_failed_write_preserves_cache_and_membership_counts(self):
        await main._store_room_cache(1, {10: 1}, {10: 2})
        await main._store_room_cache(2, {10: 2}, {})
        self.redis.mset.side_effect = ConnectionError
        with self.assertRaises(ConnectionError):
            await main._store_room_cache(1, {30: 1}, {})
        self.assertEqual(main.fans_cache_by_room[1], {10: 1})
        self.assertEqual(main.guard_cache_by_room[1], {10: 2})
        self.assertEqual(main.fan_memberships["total"], {10: 2})
        self.assertEqual(main.fan_counts["vr"], 1)
        self.redis.mset.side_effect = self.store.update
        await main._store_room_cache(1, {30: 1}, {})
        self.assertEqual(main.fan_counts["vr"], 2)

    async def test_page_failure_discards_partial_data(self):
        first = {"code": 0, "data": {"item": [{"uid": 10, "level": 3}]}}
        session = MagicMock()
        response = session.get.return_value.__aenter__.return_value
        with patch.object(main.settings, "REQUEST_INTERVAL_SECONDS", 0):
            for last in ({"code": -352}, {"code": 0, "data": {}}):
                response.json = AsyncMock(side_effect=[first, last])
                with self.assertLogs(main.logger, level="ERROR"):
                    self.assertIsNone(await main._fetch_room_data(session, 101))
            response.json = AsyncMock(
                side_effect=[first, {"code": 0, "data": {"item": None}}]
            )
            self.assertEqual(await main._fetch_room_data(session, 101), ({10: 3}, {}))

    async def test_warmup_retries_missing_room_and_keeps_last_good_snapshot(self):
        for room_id in (1, 2, 4, 5):
            await main._store_room_cache(room_id, {room_id: 1}, {})
        fetch = AsyncMock(
            side_effect=[None, ({1: 2}, {}), TimeoutError, asyncio.CancelledError]
        )
        with (
            patch.object(main, "_fetch_room_data", fetch),
            patch.object(main.aiohttp, "TCPConnector"),
            patch.object(main.aiohttp, "ClientSession"),
            patch.object(main.settings, "REQUEST_INTERVAL_SECONDS", 0),
            self.assertLogs(main.logger, level="ERROR"),
            self.assertRaises(asyncio.CancelledError),
        ):
            await main._refresh_fans_cache_forever(initial_only=True)
        self.assertEqual(
            [call.kwargs["owner_uid"] for call in fetch.await_args_list],
            [103, 103, 101, 102],
        )
        self.assertEqual(main.fans_cache_by_room[1], {1: 1})
        self.assertEqual(main.fan_counts, {"vr": 2, "psp": 1, "vup": 1, "total": 3})

    def test_group_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rooms.json"
            with patch.object(main.settings, "ROOMS_JSON_PATH", str(path)):
                for meta in ({"uid": 1}, {"uid": 1, "group": "total"}):
                    path.write_text(json.dumps({"1": meta}), encoding="utf-8")
                    with self.assertRaisesRegex(RuntimeError, "group"):
                        main._load_rooms_config()
                path.write_text(json.dumps(main.rooms_meta), encoding="utf-8")
                rooms, owners = main._load_rooms_config()
                self.assertEqual(
                    [meta["group"] for meta in rooms.values()],
                    ["vr", "vr", "psp", "vup", None],
                )
                self.assertEqual(owners, main.owner_uid_to_room_id)
