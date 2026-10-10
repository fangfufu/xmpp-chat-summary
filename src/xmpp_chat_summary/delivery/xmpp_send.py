"""One-shot XMPP delivery of a digest to the user's primary JID."""

from __future__ import annotations

import asyncio
import logging

from slixmpp import JID, ClientXMPP

from ..config import Config
from ..xmpp_ingestor import MAX_XMPP_REPLY_CHARS, _chunk_text

log = logging.getLogger(__name__)


async def send_xmpp_digest(config: Config, text: str) -> bool:
    """Connect briefly, deliver the digest, and disconnect.

    Returns ``True`` on successful delivery.
    """
    if not config.xmpp.user_primary_jid:
        raise ValueError(
            "schedule.user_primary_jid (or xmpp.user_primary_jid) is required "
            "for XMPP delivery"
        )
    target = config.xmpp.user_primary_jid
    client = ClientXMPP(config.xmpp.jid, config.xmpp.password)
    ready = asyncio.Event()

    def on_session_start(*args) -> None:
        ready.set()

    client.add_event_handler("session_start", on_session_start)
    try:
        client.connect(
            (config.xmpp.hostname, config.xmpp.port),
            use_ssl=config.xmpp.use_ssl,
        )
        await asyncio.wait_for(ready.wait(), timeout=60)
        client.send_presence()
        chunks = _chunk_text(text, MAX_XMPP_REPLY_CHARS)
        for chunk in chunks:
            client.send_message(JID(target), chunk, mtype="chat")
        log.info("Delivered digest to %s (%d chunk(s))", target, len(chunks))
        await asyncio.sleep(2.0)
        return True
    except Exception:
        log.exception("Failed to deliver digest to %s", target)
        return False
    finally:
        try:
            client.disconnect()
        except Exception:
            log.debug("Error during disconnect", exc_info=True)
