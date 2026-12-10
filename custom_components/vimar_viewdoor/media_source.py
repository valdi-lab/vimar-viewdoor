"""The monitor's picture archive in the Media panel: one folder per day, like the monitor.

A day is listed only when its folder is opened (the monitor searches one day
per request); pictures are downloaded one at a time and cached on disk.
"""
from __future__ import annotations

import asyncio
from datetime import date, timedelta

from aiohttp import web

from homeassistant.components.http import HomeAssistantView
from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.util import dt as dt_util

from .archive import is_valid_file_name
from .archive_store import ARCHIVE_DAYS, ArchiveNotFound, ArchiveStore, ArchiveUnavailable
from .const import DOMAIN

PICTURE_MIME = "image/jpeg"
_LOCKS = f"{DOMAIN}_archive_locks"


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    hass.http.register_view(ViewDoorArchiveView(hass))
    return ViewDoorMediaSource(hass)


def picture_url(entry_id: str, file_name: str) -> str:
    # Relative and without a query string, so Home Assistant signs it when resolving.
    return f"/api/{DOMAIN}/archive/{entry_id}/{file_name}"


@callback
def _stores(hass: HomeAssistant) -> dict[str, tuple[str, ArchiveStore]]:
    """Loaded monitors with an archive: entry_id -> (title, store)."""
    stores = {}
    for entry in hass.config_entries.async_loaded_entries(DOMAIN):
        backend = hass.data.get(DOMAIN, {}).get(entry.entry_id)
        store = getattr(backend, "archive", None)
        if store is not None:
            stores[entry.entry_id] = (entry.title, store)
    return stores


def _lock(hass: HomeAssistant, entry_id: str) -> asyncio.Lock:
    # Queue archive work here, not in executor threads blocked on the store lock.
    return hass.data.setdefault(_LOCKS, {}).setdefault(entry_id, asyncio.Lock())


def _today() -> date:
    return dt_util.now().date()


async def async_list_day(hass: HomeAssistant, entry_id: str, store: ArchiveStore, day: date):
    async with _lock(hass, entry_id):
        return await hass.async_add_executor_job(store.list_day, day, _today())


async def async_picture(hass: HomeAssistant, entry_id: str, store: ArchiveStore,
                        file_name: str) -> bytes:
    data = await hass.async_add_executor_job(store.cached_picture, file_name)
    if data is not None:
        return data
    async with _lock(hass, entry_id):
        return await hass.async_add_executor_job(store.picture, file_name, _today())


def _error(cls, key: str):
    return cls(translation_domain=DOMAIN, translation_key=key)


class ViewDoorMediaSource(MediaSource):
    name = "Vimar View Door"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        stores = _stores(self.hass)
        if not stores:
            raise _error(BrowseError, "archive_not_loaded")
        parts = item.identifier.split("/") if item.identifier else []
        if not parts:
            if len(stores) == 1:
                entry_id, (title, _store) = next(iter(stores.items()))
                return self._days(entry_id, title, identifier=None)
            return BrowseMediaSource(
                domain=DOMAIN, identifier=None, media_class=MediaClass.DIRECTORY,
                media_content_type="", title=self.name, can_play=False, can_expand=True,
                children_media_class=MediaClass.DIRECTORY,
                children=[self._days(entry_id, title, identifier=entry_id, with_children=False)
                          for entry_id, (title, _store) in stores.items()],
            )
        if parts[0] not in stores:
            raise _error(BrowseError, "archive_unknown_item")
        title, store = stores[parts[0]]
        if len(parts) == 1:
            return self._days(parts[0], title, identifier=parts[0])
        day = _parse_day(parts[1]) if len(parts) == 2 else None
        if day is None:
            raise _error(BrowseError, "archive_unknown_item")
        try:
            records = await async_list_day(self.hass, parts[0], store, day)
        except ArchiveUnavailable as err:
            raise _error(BrowseError, "archive_unavailable") from err
        return BrowseMediaSource(
            domain=DOMAIN, identifier=item.identifier, media_class=MediaClass.DIRECTORY,
            media_content_type="", title=day.isoformat(), can_play=False, can_expand=True,
            children_media_class=MediaClass.IMAGE,
            children=[
                BrowseMediaSource(
                    domain=DOMAIN, identifier=f"{parts[0]}/{day.isoformat()}/{record.file_name}",
                    media_class=MediaClass.IMAGE, media_content_type=PICTURE_MIME,
                    title=record.start.strftime("%H:%M:%S"), can_play=True, can_expand=False,
                    thumbnail=picture_url(parts[0], record.file_name),
                )
                for record in records
            ],
        )

    def _days(self, entry_id: str, title: str, *, identifier: str | None,
              with_children: bool = True) -> BrowseMediaSource:
        today = _today()
        days = [today - timedelta(days=offset) for offset in range(ARCHIVE_DAYS)]
        return BrowseMediaSource(
            domain=DOMAIN, identifier=identifier, media_class=MediaClass.DIRECTORY,
            media_content_type="", title=title, can_play=False, can_expand=True,
            children_media_class=MediaClass.DIRECTORY,
            children=[
                BrowseMediaSource(
                    domain=DOMAIN, identifier=f"{entry_id}/{day.isoformat()}",
                    media_class=MediaClass.DIRECTORY, media_content_type="",
                    title=day.isoformat(), can_play=False, can_expand=True,
                    children_media_class=MediaClass.IMAGE,
                )
                for day in days
            ] if with_children else None,
        )

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        parts = (item.identifier or "").split("/")
        if (len(parts) != 3 or parts[0] not in _stores(self.hass)
                or _parse_day(parts[1]) is None or not is_valid_file_name(parts[2])):
            raise _error(Unresolvable, "archive_unknown_item")
        return PlayMedia(picture_url(parts[0], parts[2]), PICTURE_MIME)


def _parse_day(value: str) -> date | None:
    try:
        day = date.fromisoformat(value)
    except ValueError:
        return None
    return day if len(value) == 10 else None


class ViewDoorArchiveView(HomeAssistantView):
    """Serve archive pictures to authenticated users (thumbnails and full size)."""

    url = f"/api/{DOMAIN}/archive/{{entry_id}}/{{file_name}}"
    name = f"api:{DOMAIN}:archive"

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    async def get(self, request: web.Request, entry_id: str, file_name: str) -> web.Response:
        store = _stores(self.hass).get(entry_id)
        if store is None or not is_valid_file_name(file_name):
            raise web.HTTPNotFound
        try:
            data = await async_picture(self.hass, entry_id, store[1], file_name)
        except ArchiveNotFound as err:
            raise web.HTTPNotFound from err
        except ArchiveUnavailable as err:
            raise web.HTTPServiceUnavailable from err
        return web.Response(body=data, content_type=PICTURE_MIME,
                            headers={"Cache-Control": "private, max-age=86400"})
