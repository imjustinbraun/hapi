from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
import logging
import time
from dataclasses import dataclass

import aiohttp

log = logging.getLogger("mfd.trello")


@dataclass(frozen=True)
class TrelloCard:
    list_name: str
    name: str
    due: str | None
    labels: tuple[str, ...]
    due_complete: bool = False
    members: tuple[str, ...] = ()
    label_colors: tuple[str, ...] = ()
    due_raw: str | None = None   # full ISO due (notifications page n1)


class TrelloStore:
    """Read-only Trello board store."""

    def __init__(self, api_key: str, api_token: str, board_id: str, refresh_s: int = 300,
                 snapshot_path: str = "", tz_name: str = "America/Chicago") -> None:
        self.snapshot_path = snapshot_path
        self.tz_name = tz_name
        self.snapshot_generated_ts: int = 0
        self.source: str = ""
        self._snap_mtime: float = -1.0
        self.api_key = api_key
        self.api_token = api_token
        self.board_id = board_id
        self.refresh_s = refresh_s
        self.board_name: str = ""
        self.cards: list[TrelloCard] = []
        self.last_ok_ts: int = 0
        self.last_error: str = ""
        self._stop = asyncio.Event()

    @property
    def has_api(self) -> bool:
        return bool(self.api_key and self.api_token and self.board_id)

    @property
    def configured(self) -> bool:
        return self.has_api or bool(self.snapshot_path and Path(self.snapshot_path).is_file())

    @property
    def uses_snapshot(self) -> bool:
        return not self.has_api and bool(self.snapshot_path)

    def load_snapshot(self) -> None:
        """Load a local JSON snapshot written by an agent that read Trello (read-only)."""
        path = Path(self.snapshot_path)
        if not path.is_file():
            self.cards = []
            self.last_ok_ts = 0
            return
        mtime = path.stat().st_mtime
        if mtime == self._snap_mtime:
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        tz = ZoneInfo(self.tz_name)
        cards: list[TrelloCard] = []
        for c in data.get("cards", []):
            due_raw = c.get("due")
            due = None
            if due_raw:
                try:
                    due = datetime.fromisoformat(str(due_raw).replace("Z", "+00:00")).astimezone(tz).strftime("%m/%d")
                except ValueError:
                    due = str(due_raw)[:10]
            cards.append(TrelloCard(
                list_name=str(c.get("list_name", "")),
                name=str(c.get("name", "")),
                due=due,
                labels=tuple(str(x) for x in c.get("labels", []) if x),
                members=tuple(str(x) for x in (c.get("members") or []) if x),
                label_colors=tuple(str(x) for x in (c.get("label_colors") or []) if x),
                due_raw=str(due_raw) if due_raw else None,
                due_complete=bool(c.get("due_complete")),
            ))
        self.cards = cards
        self.board_name = str(data.get("board_name", ""))
        gen = str(data.get("generated_at", ""))
        try:
            self.snapshot_generated_ts = int(datetime.fromisoformat(gen.replace("Z", "+00:00")).timestamp())
        except ValueError:
            self.snapshot_generated_ts = int(mtime)
        self.last_ok_ts = self.snapshot_generated_ts
        self.source = str(data.get("source", "snapshot"))
        self._snap_mtime = mtime
        self.last_error = ""
        log.info("Trello snapshot loaded: %d cards", len(cards))

    def stop(self) -> None:
        self._stop.set()

    async def refresh_once(self) -> None:
        if not self.configured:
            return
        params = {"key": self.api_key, "token": self.api_token}
        timeout = aiohttp.ClientTimeout(total=15)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    f"https://api.trello.com/1/boards/{self.board_id}",
                    params={**params, "fields": "name"},
                ) as r_b:
                    if r_b.status != 200:
                        raise RuntimeError(f"Trello board HTTP {r_b.status}")
                    bdata = await r_b.json()
                    self.board_name = str(bdata.get("name", ""))

                async with session.get(
                    f"https://api.trello.com/1/boards/{self.board_id}/lists",
                    params={**params, "filter": "open", "fields": "id,name"},
                ) as r_l:
                    if r_l.status != 200:
                        raise RuntimeError(f"Trello lists HTTP {r_l.status}")
                    lists = await r_l.json()
                list_map = {str(x["id"]): str(x["name"]) for x in lists}

                async with session.get(
                    f"https://api.trello.com/1/boards/{self.board_id}/cards",
                    params={**params, "filter": "open", "fields": "name,idList,due,labels"},
                ) as r_c:
                    if r_c.status != 200:
                        raise RuntimeError(f"Trello cards HTTP {r_c.status}")
                    raw_cards = await r_c.json()

            cards: list[TrelloCard] = []
            for c in raw_cards:
                lname = list_map.get(str(c.get("idList", "")), "OTHER")
                lbls = tuple(str(lb.get("name", "")) for lb in c.get("labels", []) if lb.get("name"))
                due = str(c["due"])[:10] if c.get("due") else None
                cards.append(TrelloCard(list_name=lname, name=str(c.get("name", "")), due=due, labels=lbls,
                                        due_raw=str(c["due"]) if c.get("due") else None))

            self.cards = cards
            self.last_ok_ts = int(time.time())
            self.last_error = ""
            log.info("Trello refreshed: %d open cards on %s", len(cards), self.board_name or self.board_id)
        except Exception as exc:
            self.last_error = str(exc)
            log.warning("Trello refresh failed: %s", exc)

    async def run(self) -> None:
        if self.uses_snapshot:
            while not self._stop.is_set():
                try:
                    self.load_snapshot()
                except Exception as exc:
                    self.last_error = str(exc)
                    log.warning("Trello snapshot load failed: %s", exc)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=60)
                except asyncio.TimeoutError:
                    pass
            return
        if not self.configured:
            return
        while not self._stop.is_set():
            await self.refresh_once()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.refresh_s)
            except asyncio.TimeoutError:
                pass
