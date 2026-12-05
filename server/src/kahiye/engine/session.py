import asyncio
import contextlib
import itertools
import time
from collections.abc import Awaitable, Callable, Coroutine
from datetime import UTC
from typing import Any
from uuid import UUID

import httpx
import structlog
from procrastinate.exceptions import ConnectorException
from sqlalchemy import func, update
from sqlalchemy.dialects.postgresql import insert

from kahiye.audio import SpeechError
from kahiye.compiler import fixed_text_cache_key, load_platform_texts, render
from kahiye.contracts import FixedTextKey, Locale
from kahiye.contracts.compiled import FixedText, PolicyTransferTarget
from kahiye.core.db import DB_UNREACHABLE, tenant_tx
from kahiye.core.ids import new_id
from kahiye.core.models.runtime import Call, CallEvent, CallTurn
from kahiye.core.phone import phone_hmac
from kahiye.core.storage import StorageError
from kahiye.core.tokens import callback_ttl_s, mint_token
from kahiye.core.urls import voice_url
from kahiye.engine.binder import farewell_node
from kahiye.engine.deps import EngineDeps
from kahiye.engine.line import line_for
from kahiye.engine.media import CallMedia
from kahiye.engine.pipeline import CallHandle, CallHooks, PipelineBuildError, build_call, opening_wait_s
from kahiye.engine.processors import metrics_summary
from kahiye.engine.record import CallRecord
from kahiye.engine.recording import upload_recording
from kahiye.engine.socket import ClaimedCall
from kahiye.engine.tools.builtins import (
    bind_identity,
    commit_next_action,
    escalate_delivery,
    mark_recording_declined,
    mark_recording_discarded,
    write_dnc,
    write_event_now,
)
from kahiye.jobs.audio import defer_prerender
from kahiye.postcall import finish_call
from kahiye.telephony.plivo.applications import PlivoApiError

FLUSH_S = 5.0
CALL_HEARTBEAT_S = 15.0
FAREWELL_DRAIN_S = 6.0
HARD_STOP_S = 5.0
DEGRADED_DRAIN_PAD_S = 0.5
LINE_PAD_S = 0.3
TRANSFER_LINE_PAD_S = 0.3
STREAM_STOP_AFTER_S = 2.0
SPOKEN_S_PER_CHAR = 0.06
ULAW_BYTES_PER_S = 8000
# Carrier and jitter delay between the last disclosure frame queued and the caller hearing it.
DISCLOSURE_HEARD_MARGIN_MS = 300
OUTAGE_LIMIT_S = 600.0
RETRY_S = (0.5, 1.0, 2.0, 5.0)
SEQ_KEY = ["tenant_id", "call_id", "seq"]
logger = structlog.get_logger()


async def flush(deps: EngineDeps, call: ClaimedCall, record: CallRecord, *, heartbeat: bool = False) -> bool:
    turns, events = record.drain()
    ids = {"tenant_id": call.tenant_id, "call_id": call.call_id}
    try:
        async with tenant_tx(deps.db, call.tenant_id) as conn:
            if turns:
                rows = [ids | vars(turn) | {"id": new_id()} for turn in turns]
                await conn.execute(insert(CallTurn).on_conflict_do_nothing(index_elements=SEQ_KEY), rows)
            if events:
                rows = [ids | vars(event) | {"id": new_id()} for event in events]
                await conn.execute(insert(CallEvent).on_conflict_do_nothing(index_elements=SEQ_KEY), rows)
            if heartbeat:
                await conn.execute(update(Call).where(Call.id == call.call_id).values(heartbeat_at=func.now()))
    except DB_UNREACHABLE as err:
        record.requeue(turns, events)
        logger.error("call_flush_failed", turns=len(turns), events=len(events), error=repr(err))
        return False
    return True


class CallSession:
    handle: CallHandle

    def __init__(self, deps: EngineDeps, media: CallMedia, call: ClaimedCall):
        self.deps, self.media, self.call = deps, media, call
        self.line = line_for(deps, call)
        self.connected = False
        self.record = CallRecord(started=time.monotonic(), event_seq=call.event_seq)
        self.reason: str | None = None
        self.language: Locale = call.compiled.language.pinned
        self.closing = False
        self.hung_up = False
        self.probes = 0
        self.opted_out = False
        self.transferring: asyncio.Task[int] | None = None
        self.transfer_lock = asyncio.Lock()
        self.transferred = False
        self.escalated = False
        self.declined = False
        self.identity_confirmed = False
        self.disclosed = False
        self.disclosure_end_ms: int | None = None
        self.cut_ms: int | None = None
        self.dnc_retry: dict[str, Any] | None = None
        self.degraded = False
        self.hard_stopped = False
        self.tasks: set[asyncio.Task[Any]] = set()

    def end_with(self, reason: str) -> bool:
        if self.reason is not None:
            return False
        self.reason = reason
        return True

    def claim(self, reason: str, *, preempt: bool = False) -> bool:
        if self.end_with(reason):
            return True
        if not preempt or self.hung_up or self.handle.finished:
            return False
        logger.info("ending_preempted", reason=reason, preempted=self.reason)
        self.reason = reason
        return True

    def spawn(self, work: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(work)
        self.tasks.add(task)
        task.add_done_callback(self.task_done)
        return task

    async def detached(self, work: Coroutine[Any, Any, dict[str, Any]]) -> dict[str, Any]:
        return await asyncio.shield(self.spawn(work))

    def task_done(self, task: asyncio.Task[Any]) -> None:
        self.tasks.discard(task)
        if not task.cancelled() and (err := task.exception()) is not None:
            logger.error("session_task_failed", error=repr(err))

    async def cancel_after(self, seconds: float, reason: str | None = None) -> None:
        await asyncio.sleep(seconds)
        if reason is None or self.end_with(reason):
            logger.info("call_cancel", reason=reason or self.reason)
            await self.cancel()

    async def cancel(self) -> None:
        self.cut()
        await self.handle.cancel()
        self.spawn(self.hard_stop())

    async def hard_stop(self) -> None:
        await asyncio.sleep(HARD_STOP_S)
        if self.hard_stopped or self.handle.finished:
            return
        self.hard_stopped = True
        logger.error("pipeline_hard_cancelled", ending=self.reason)
        await self.handle.hard_cancel()

    async def persist(self) -> None:
        beat = time.monotonic()
        while True:
            await asyncio.sleep(FLUSH_S)
            due = time.monotonic() - beat >= CALL_HEARTBEAT_S
            if await flush(self.deps, self.call, self.record, heartbeat=due) and due:
                beat = time.monotonic()

    async def cached(self, audio_key: str | None) -> bytes | None:
        if audio_key is None:
            return None
        try:
            return await self.deps.audio.get(audio_key)
        except StorageError as err:
            logger.warning("audio_cache_unavailable", audio_key=audio_key, error=str(err))
            return None

    def text(self, key: FixedTextKey) -> FixedText:
        return self.call.compiled.fixed_texts[self.language][key]

    async def say(self, key: FixedTextKey, *, interruptible: bool) -> float:
        text, handle = self.text(key), self.handle
        if (audio := await self.cached(text.audio_key)) is not None:
            await handle.play_cached(audio, text=text.text, interruptible=interruptible)
            return len(audio) / ULAW_BYTES_PER_S
        if handle.tts_usable():
            await handle.speak(text.text)
            return SPOKEN_S_PER_CHAR * len(text.text)
        logger.error("line_audio_missing", key=key)
        return 0.0

    async def close(
        self, reason: str, line: FixedTextKey | None, *, preempt: bool = False, interrupt: bool = False
    ) -> bool:
        if not self.claim(reason, preempt=preempt):
            return False
        self.closing = True
        logger.info("call_closing", reason=reason, line=line)
        try:
            if interrupt:
                await self.handle.interrupt_bot()
            text = self.text(line) if line is not None else None
            if text is None:
                await self.handle.end()
            elif (audio := await self.cached(text.audio_key)) is not None:
                await self.handle.play_cached(audio, text=text.text, interruptible=False)
                self.spawn(self.end_after(self.handle.injector.queued_s() + LINE_PAD_S))
            else:
                await self.handle.flow.set_node_from_config(farewell_node(text.text))
        finally:
            self.spawn(self.cancel_after(FAREWELL_DRAIN_S))
        return True

    async def end_after(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        await self.handle.end()

    async def on_user_idle(self) -> None:
        if self.reason is not None or self.handle.tool_pending or self.handle.watchdog.pending:
            return
        if self.probes >= self.call.compiled.policies.limits.max_probes:
            await self.close("silence", "farewell")
            return
        self.probes += 1
        self.record.add_event("silence_probe", {"n": self.probes})
        await self.say("silence_probe", interruptible=True)

    def on_user_turn(self) -> None:
        self.probes = 0

    async def watch_duration(self) -> None:
        compiled = self.call.compiled
        total_s = compiled.policies.limits.max_duration_s
        wrap_s = compiled.turn_profile.config.max_duration.wrap_up_before_end_s
        if 0 < wrap_s < total_s:
            await asyncio.sleep(total_s - wrap_s)
            if self.reason is None:
                self.record.add_event("wrap_up", {})
                try:
                    await self.say("wrap_up", interruptible=False)
                    await self.handle.note("wrap_up", load_platform_texts().wrap_up_note)
                except Exception as err:
                    logger.error("wrap_up_failed", error=repr(err))
            total_s = wrap_s
        await asyncio.sleep(total_s)
        await self.close("max_duration", "farewell")

    async def opener(self) -> None:
        try:
            await self.opening()
        except Exception as err:
            logger.error("opener_failed", error=repr(err))
            self.record.add_event("opener_failed", {"error": repr(err)})
            if not self.disclosed:
                try:
                    await self.discard_undisclosed()
                finally:
                    await self.degrade(f"opener failed before the disclosure: {err!r}")
        finally:
            self.handle.open_gate()

    async def discard_undisclosed(self) -> None:
        call = self.call
        if not call.compiled.policies.recording or self.handle.discarded:
            return
        await self.handle.discard_recording()
        self.record.add_event("recording_discarded", {"reason": "no_disclosure"})
        try:
            await mark_recording_discarded(self.deps.db, tenant_id=call.tenant_id, call_id=call.call_id)
        except DB_UNREACHABLE as err:
            logger.error("recording_discard_failed", error=repr(err))

    async def opening(self) -> None:
        compiled, handle, record = self.call.compiled, self.handle, self.record
        if compiled.policies.recording:
            await handle.start_recording()
        await handle.initialize_flow()
        locale = self.language
        texts, voice = compiled.fixed_texts[locale], compiled.providers.tts[locale]
        disclosure, greeting = texts["disclosure"], texts.get("greeting")
        audio, greeting_audio = await asyncio.gather(
            self.cached(disclosure.audio_key), self.cached(greeting.audio_key if greeting is not None else None)
        )
        if (wait_s := opening_wait_s(compiled)) is not None:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(handle.user_stopped.wait(), wait_s)
        if self.reason is not None:
            return
        source = "cache" if audio is not None else "live_tts"
        if audio is None:
            cache_key = fixed_text_cache_key(disclosure.text, locale, voice)
            record.add_event("disclosure_cache_miss", {"locale": locale, "cache_key": cache_key})
            try:
                await defer_prerender(self.deps.jobs, self.call.tenant_id)
            except (ConnectorException, *DB_UNREACHABLE) as err:
                logger.error("prerender_defer_failed", error=repr(err))
            try:
                audio = await self.deps.speech.synthesise(disclosure.text, locale, voice)
            except SpeechError as err:
                self.on_error(f"disclosure synthesis failed: {err}")
                await self.discard_undisclosed()
                await self.cancel()
                return
        if dropped := handle.open_gate():
            record.add_event("opener_gate_dropped", {"count": dropped})
        await handle.play_cached(audio, text=disclosure.text, interruptible=False)
        self.disclosed, self.disclosure_end_ms = True, handle.injector.queued_until_ms
        record.add_event(
            "disclosure_played",
            {
                "template_version": compiled.compliance.disclosure_template_version,
                "locale": locale,
                "audio_key": disclosure.audio_key if source == "cache" else None,
                "source": source,
            },
        )
        if greeting is None or not greeting.text:
            if dropped:
                await handle.run_llm()
            return
        if greeting_audio is not None:
            await handle.play_cached(greeting_audio, text=greeting.text, interruptible=True)
        else:
            await handle.speak(greeting.text)

    async def on_connected(self) -> None:
        self.connected = True
        self.spawn(self.opener())
        if self.handle.stt_fault is not None:
            self.spawn(self.handle.stt_fault())

    def locale(self) -> Locale:
        return self.language

    def end_call(self, reason: str) -> bool:
        self.record.add_event("tool_call", {"name": "end_call", "reason": reason})
        accepted = self.end_with(reason)
        logger.info("end_call_requested", reason=reason, accepted=accepted, ending=self.reason)
        if accepted:
            self.closing = True
            self.spawn(self.cancel_after(FAREWELL_DRAIN_S))
        return accepted

    def record_event(self, type: str, payload: dict[str, Any]) -> None:
        self.record.add_event(type, payload)

    async def confirm_identity(self, candidate: int | None) -> None:
        info = self.call.compiled.call
        if self.identity_confirmed:
            return
        if candidate is None:
            self.confirmed_identity(None, info.contact_id)
            return
        if not 1 <= candidate <= len(info.candidates):
            return
        contact_id = info.candidates[candidate - 1]
        if info.is_test:
            self.confirmed_identity(candidate, contact_id)
            return
        await asyncio.shield(self.spawn(self.binding(candidate, contact_id)))

    def confirmed_identity(self, candidate: int | None, contact_id: UUID | None) -> None:
        self.identity_confirmed = True
        payload = {"candidate": candidate, "contact_id": None if contact_id is None else str(contact_id)}
        self.record.add_event("identity_confirmed", payload)

    async def binding(self, candidate: int, contact_id: UUID) -> None:
        call = self.call
        try:
            bound = await bind_identity(
                self.deps.db, tenant_id=call.tenant_id, call_id=call.call_id, contact_id=contact_id
            )
        except DB_UNREACHABLE as err:
            logger.error("identity_bind_failed", candidate=candidate, error=repr(err))
            return
        if bound is None:
            return
        self.confirmed_identity(candidate, contact_id)
        if bound["mismatch"] and (route := bound["route"]) is not None:
            payload = {
                "contact_id": str(contact_id),
                "would_route_agent_version_id": route["agent_version_id"],
                "rule_id": route["rule_id"],
            }
            self.record.add_event("identity_route_mismatch", payload)

    async def opt_out(self, source: str) -> dict[str, Any]:
        return await self.detached(self.opting_out(source))

    async def opting_out(self, source: str) -> dict[str, Any]:
        if self.opted_out:
            return {"status": "opted_out"}
        self.opted_out = True
        if self.transferring is not None and not self.escalated:
            self.transferring.cancel()
        call, settings = self.call, self.deps.settings
        if self.line.simulated:
            logger.info("dnc_skipped", reason="test_call")
            self.record.add_event("dnc_skipped", {"reason": "test_call"})
        elif call.caller_e164 is None or settings.phone_hmac_key is None:
            reason = "caller_e164_missing" if call.caller_e164 is None else "phone_hmac_key_missing"
            logger.error("dnc_skipped", reason=reason)
            self.record.add_event("dnc_skipped", {"reason": reason})
        else:
            row = {
                "tenant_id": call.tenant_id,
                "phone_hmac": phone_hmac(settings.phone_hmac_key, call.caller_e164),
                "call_id": call.call_id,
                "source": "in_call_phrase" if source == "phrase" else "in_call_tool",
            }
            try:
                await write_dnc(self.deps.db, **row)
            except DB_UNREACHABLE as err:
                logger.error("dnc_write_failed", error=repr(err))
                self.record.add_event("dnc_write_failed", {"error": repr(err)})
                self.dnc_retry = row
        self.record.add_event("opt_out", {"source": source})
        await self.close("opt_out", "opt_out_confirmation")
        return {"status": "opted_out"}

    async def decline_recording(self, source: str) -> dict[str, Any]:
        return await self.detached(self.declining(source))

    async def declining(self, source: str) -> dict[str, Any]:
        if not self.call.compiled.policies.recording:
            return {"status": "unavailable"}
        if self.declined:
            return {"status": "recording_declined"}
        self.declined = True
        await self.handle.discard_recording()
        try:
            await mark_recording_declined(self.deps.db, tenant_id=self.call.tenant_id, call_id=self.call.call_id)
        except DB_UNREACHABLE as err:
            logger.error("recording_decline_failed", error=repr(err))
        self.record.add_event("recording_declined", {"source": source})
        if not self.closing:
            await self.say("recording_stopped", interruptible=False)
        return {"status": "recording_declined"}

    async def switch_language(self, locale: Locale) -> dict[str, Any]:
        compiled = self.call.compiled
        if locale not in compiled.language.allowed:
            return {"status": "unsupported"}
        previous, self.language = self.language, locale
        await self.handle.switch_language(locale, compiled.providers.tts[locale])
        note = render(load_platform_texts().language_switch_note, {"locale": locale}, strict=True)
        await self.handle.note("language_switch", note)
        self.record.add_event("language_switch", {"from": previous, "to": locale})
        return {"status": "switched", "locale": locale}

    async def transfer(self, target_label: str) -> dict[str, Any]:
        return await self.detached(self.transfer_to(target_label))

    async def transfer_to(self, target_label: str) -> dict[str, Any]:
        targets = self.call.compiled.policies.transfer.targets
        if (target := next((t for t in targets if t.label == target_label), None)) is None:
            return {"status": "unknown_target"}
        if self.reason is not None or self.escalated or self.opted_out or self.transfer_lock.locked():
            return {"status": "unavailable"}
        if not await self.transfer_out("transfer", target, "transfer_line"):
            return {"status": "escalating" if self.superseded("transfer") else "unavailable"}
        return {"status": "transferring"}

    async def transfer_out(
        self,
        reason: str,
        target: PolicyTransferTarget,
        line: FixedTextKey | None,
        *,
        on_requested: Callable[[str], Awaitable[None]] | None = None,
    ) -> bool:
        async with self.transfer_lock:
            status = await self.request_transfer(reason, target)
            outcome = "connected" if status is not None and 200 <= status < 300 else "failed"
            if outcome == "failed" and self.superseded(reason):
                outcome = "superseded"
            if outcome == "connected" and self.line.simulated:
                outcome, status = "simulated", None
            self.record.add_event("transfer", {"target": target.label, "outcome": outcome, "status_code": status})
            if outcome == "failed" and not self.line.simulated:
                await self.clear_next_action()
        if on_requested is not None:
            await on_requested(outcome)
        if outcome not in ("connected", "simulated"):
            return False
        self.transferred = True
        preempt = reason == "escalated"
        if not self.claim(reason, preempt=preempt):
            logger.info("call_transferred_unclaimed", reason=reason, target=target.label, ending=self.reason)
            self.spawn(self.stop_stream_after(STREAM_STOP_AFTER_S))
            return True
        self.closing = True
        logger.info("call_transferred", reason=reason, target=target.label)
        if preempt:
            await self.handle.interrupt_bot()
        self.handle.mute_user()
        spoken_s = await self.say(line, interruptible=False) if line is not None else 0.0
        queued_s = self.handle.injector.queued_s()
        await asyncio.sleep(queued_s + TRANSFER_LINE_PAD_S)
        await self.handle.end()
        self.spawn(self.stop_stream_after(STREAM_STOP_AFTER_S + max(spoken_s - queued_s, 0.0)))
        self.spawn(self.cancel_after(FAREWELL_DRAIN_S))
        return True

    def superseded(self, reason: str) -> bool:
        return reason != "escalated" and self.escalated

    def transfer_blocked(self, reason: str) -> bool:
        return self.superseded(reason) or self.hung_up or (self.opted_out and reason != "escalated")

    async def request_transfer(self, reason: str, target: PolicyTransferTarget) -> int | None:
        call, deps = self.call, self.deps
        if self.line.simulated:
            return None if self.transfer_blocked(reason) else 200
        action = {"kind": "transfer", "label": target.label, "e164": target.e164, "caller_id_e164": call.did_e164}
        ttl_s = callback_ttl_s(call.compiled.policies.limits.max_duration_s)
        token = mint_token(
            deps.settings,
            call_id=call.call_id,
            tenant_id=call.tenant_id,
            purpose="callback",
            ttl_s=ttl_s,
            now=deps.clock().timestamp(),
        )
        status: int | None = None
        try:
            await commit_next_action(deps.db, tenant_id=call.tenant_id, call_id=call.call_id, action=action)
            if self.transfer_blocked(reason):
                return None
            xml_url = voice_url(deps.settings, f"/plivo/transfer-xml/{token}")
            self.transferring = asyncio.ensure_future(self.line.transfer(xml_url))
            await asyncio.wait({self.transferring})
            if not self.transferring.cancelled():
                status = self.transferring.result()
        except PlivoApiError as err:
            status = err.status_code
        except (httpx.HTTPError, *DB_UNREACHABLE) as err:
            logger.error("transfer_request_failed", error=repr(err))
        finally:
            self.transferring = None
        return status

    async def clear_next_action(self) -> None:
        call = self.call
        try:
            await commit_next_action(self.deps.db, tenant_id=call.tenant_id, call_id=call.call_id, action=None)
        except DB_UNREACHABLE as err:
            logger.error("next_action_clear_failed", error=repr(err))

    async def stop_stream_after(self, seconds: float) -> None:
        if self.line.simulated:
            return
        await asyncio.sleep(seconds)
        try:
            await self.line.stop_stream()
            status = "sent"
        except (httpx.HTTPError, PlivoApiError) as err:
            logger.error("stream_stop_failed", error=repr(err))
            status = "failed"
        self.record.add_event("stream_stop", {"status": status})

    async def escalate(self, reason: str | None, phrase: str | None, source: str) -> dict[str, Any]:
        return await self.detached(self.escalating(reason, phrase, source))

    async def escalating(self, reason: str | None, phrase: str | None, source: str) -> dict[str, Any]:
        if self.escalated:
            return {"status": "escalated"}
        self.escalated = True
        policies = self.call.compiled.policies
        target = next((target for target in policies.transfer.targets if target.urgent), None)
        label = target.label if target is not None else None
        page = logger.info if self.call.compiled.call.is_test else logger.error
        page("escalation_paged", source=source, target=label)
        if self.transferring is not None:
            self.transferring.cancel()

        async def alert(outcome: str) -> None:
            payload = {"source": source, "reason": reason, "phrase": phrase, "target": label, "outcome": outcome}
            try:
                await self.alert(payload)
            except Exception as err:
                logger.error("escalation_alert_failed", error=repr(err))
                self.record.add_event("escalation_alert_failed", {"error": repr(err), "outcome": outcome})

        line = "escalation_handoff" if policies.escalation.warm_transfer else None
        if target is None:
            page("escalation_target_missing")
            await alert("failed")
            await self.close("escalated", "escalation_alerted", preempt=True, interrupt=True)
        elif not await self.transfer_out("escalated", target, line, on_requested=alert):
            await self.close("escalated", "escalation_alerted", preempt=True, interrupt=True)
        return {"status": "escalated"}

    async def alert(self, payload: dict[str, Any]) -> None:
        call, row = self.call, self.record.reserve_event("escalation", payload)
        try:
            await write_event_now(self.deps.db, tenant_id=call.tenant_id, call_id=call.call_id, row=row)
        except DB_UNREACHABLE as err:
            logger.error("escalation_event_failed", error=repr(err))
            self.record.requeue([], [row])
            return
        await escalate_delivery(
            self.deps.db,
            self.deps.jobs,
            tenant_id=call.tenant_id,
            call_id=call.call_id,
            event_seq=row.seq,
            is_test=call.compiled.call.is_test,
        )

    def cut(self) -> None:
        if self.cut_ms is None:
            self.cut_ms = self.record.elapsed_ms()

    def disclosure_heard(self) -> bool:
        if self.disclosure_end_ms is None:
            return False
        ended_ms = self.cut_ms if self.cut_ms is not None else self.record.elapsed_ms()
        return ended_ms >= self.disclosure_end_ms + DISCLOSURE_HEARD_MARGIN_MS

    def on_disconnected(self) -> None:
        first = not self.hung_up
        self.cut()
        self.hung_up = True
        if self.transferring is not None:
            self.transferring.cancel()
        if self.connected or not self.line.simulated:
            self.end_with("callee_hangup")
        else:
            if first:
                self.record.add_event("webrtc_not_connected", {})
            self.end_with("other")
        logger.info("media_disconnected", ending=self.reason, connected=self.connected)
        self.spawn(self.hard_stop())

    def on_idle(self) -> None:
        self.end_with("silence")
        self.spawn(self.hard_stop())

    def on_error(self, message: str) -> None:
        self.record.add_event("error", {"kind": "provider", "message": message})
        self.end_with("provider_error")

    async def degrade(self, message: str) -> None:
        if self.degraded or self.closing:
            return
        self.degraded = True
        self.on_error(message)
        handle, drain = self.handle, DEGRADED_DRAIN_PAD_S
        try:
            await handle.interrupt_bot()
            handle.mute_user()
            drain += handle.injector.queued_s()
            for name in ("apology", "closing"):
                drain += await self.say(name, interruptible=False)
        finally:
            self.spawn(self.cancel_after(drain))

    async def play_filler(self) -> None:
        filler = self.text("ttft_filler")
        if (audio := await self.cached(filler.audio_key)) is not None:
            await self.handle.play_cached(audio, text=filler.text, interruptible=True)

    def latency(self) -> tuple[dict[str, Any], dict[str, Any]]:
        latency, usage = metrics_summary(self.handle.metrics, self.handle.timer)
        meter, call, watchdog = self.handle.meter, self.call, self.handle.watchdog
        if meter.barge_ins is not None:
            latency["interruptions"] = meter.barge_ins
        latency |= {"failovers": watchdog.failovers, "ttft_fallbacks": watchdog.fallbacks}
        if (p5 := meter.media_in_per_s_p5) is not None:
            latency["media_in_per_s_p5"] = round(p5)
        if meter.first_play_at is not None and call.answer_webhook_ms is not None:
            received = call.answered_at.timestamp() - call.answer_webhook_ms / 1000
            latency["ttfa_ms"] = round((meter.first_play_at - received) * 1000)
        return latency, usage

    async def hang_up(self) -> None:
        if self.transferred:
            return
        try:
            await self.line.hangup()
        except (httpx.HTTPError, PlivoApiError) as err:
            logger.error("call_hangup_failed", error=repr(err))

    async def retry_dnc(self) -> None:
        if (row := self.dnc_retry) is None:
            return
        self.dnc_retry = None
        try:
            await write_dnc(self.deps.db, **row)
        except DB_UNREACHABLE as err:
            logger.error("dnc_write_failed", error=repr(err), retry=True)
            self.record.add_event("dnc_write_failed", {"error": repr(err), "retry": True})
            return
        logger.info("dnc_write_retried")

    async def finish(self, latency: dict[str, Any], usage: dict[str, Any]) -> None:
        await self.retry_dnc()
        deps, call, reason = self.deps, self.call, self.reason or "other"
        seq, deadline = self.record.next_event_seq(), time.monotonic() + OUTAGE_LIMIT_S
        for attempt in itertools.count():
            try:
                if await flush(deps, call, self.record):
                    await finish_call(
                        deps.db,
                        deps.jobs,
                        tenant_id=call.tenant_id,
                        call_id=call.call_id,
                        ended_reason=reason,
                        slot_reason="completed",
                        source="engine",
                        latency=latency,
                        usage=usage,
                        event_seq=seq,
                        fields=self.fields(),
                    )
                    logger.info("call_finished", ended_reason=reason)
                    return
            except ConnectorException as err:
                logger.error("postcall_defer_failed", ended_reason=reason, error=repr(err))
                return
            except DB_UNREACHABLE as err:
                logger.error("call_finish_failed", attempt=attempt, error=repr(err))
            if time.monotonic() >= deadline:
                logger.error("call_finish_abandoned", ended_reason=reason)
                return
            await asyncio.sleep(RETRY_S[min(attempt, len(RETRY_S) - 1)])

    def fields(self) -> dict[str, Any] | None:
        fields = self.handle.flow.state.get("fields") if hasattr(self, "handle") else None
        if fields and (message := fields.get("message")) is not None and not message.get("callback_e164"):
            message["callback_e164"] = self.call.caller_e164
        return fields

    def upload(self, recording: bytes) -> None:
        call = self.call
        work = upload_recording(
            self.deps,
            tenant_id=call.tenant_id,
            call_id=call.call_id,
            day=call.media_started_at.astimezone(UTC).date(),
            stereo=recording,
        )
        task = asyncio.create_task(work)
        self.deps.background.add(task)
        task.add_done_callback(self.uploaded)

    def uploaded(self, task: asyncio.Task[None]) -> None:
        self.deps.background.discard(task)
        if not task.cancelled() and (err := task.exception()) is not None:
            logger.error("recording_upload_crashed", call_id=str(self.call.call_id), error=repr(err))

    def hooks(self) -> CallHooks:
        return CallHooks(
            self.on_connected,
            self.end_call,
            self.on_disconnected,
            self.on_idle,
            self.degrade,
            self.play_filler,
            self.on_user_idle,
            self.on_user_turn,
            self.on_phrase,
        )

    async def on_phrase(self, name: str, phrase: str) -> None:
        if name == "opt_out":
            await self.opt_out("phrase")
        elif name == "decline_recording":
            await self.decline_recording("phrase")
        elif name == "escalation":
            await self.escalate(None, phrase, "phrase")

    async def live(self) -> None:
        self.spawn(self.watch_duration())
        await self.handle.run()

    async def run(self) -> None:
        latency: dict[str, Any] = {}
        usage: dict[str, Any] = {}
        recording: bytes | None = None
        try:
            self.handle = build_call(
                self.call.compiled, self.media, self.deps.providers, self.record, self.hooks(), self
            )
            self.handle.gate.armed = True
            self.spawn(self.persist())
            await self.live()
            logger.info("pipeline_finished", ending=self.reason)
            if not self.disclosure_heard():
                await self.discard_undisclosed()
            latency, usage = self.latency()
            recording = self.handle.recording
        except PipelineBuildError as err:
            self.on_error(str(err))
        finally:
            for task in list(self.tasks):
                task.cancel()
            await self.hang_up()
            await self.finish(latency, usage)
        if recording and self.call.compiled.policies.recording:
            self.upload(recording)


async def run_call(deps: EngineDeps, media: CallMedia, call: ClaimedCall) -> None:
    await CallSession(deps, media, call).run()
