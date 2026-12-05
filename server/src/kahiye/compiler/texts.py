from functools import cache
from importlib.resources import files
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from kahiye.contracts import Locale


class Texts(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class PhraseSets(Texts):
    opt_out: list[str] = Field(min_length=1)
    escalation: list[str] = Field(min_length=1)
    decline_recording: list[str] = Field(min_length=1)


class LocaleTexts(Texts):
    disclosure: str
    automated_notice: str
    recording_notice: str
    human_offer: str
    farewell: str
    apology: str
    closing: str
    tool_wait_filler: str
    ttft_filler: str
    silence_probe: str
    wrap_up: str
    voicemail: str
    transfer_line: str
    escalation_handoff: str
    escalation_alerted: str
    recording_stopped: str
    opt_out_confirmation: str
    take_message_prompt: str
    busy_line: str
    fallback_apology: str
    backchannels: list[str]
    language_rules: dict[Literal["none", "hinglish"], str]
    phrases: PhraseSets
    loanwords: dict[str, str] = Field(default_factory=dict)


class PlatformTexts(Texts):
    locales: dict[Locale, LocaleTexts]
    persona_block: str
    address_styles: dict[Literal["formal", "informal", "first_name", "title_surname"], str]
    voice_genders: dict[str, Literal["female", "male"]]
    persona_genders: dict[Literal["female", "male"], str]
    goals_heading: str
    end_call_task: str
    step_overview_heading: str
    step_rules: str
    verify_identity_task: str
    take_message_task: str
    summary_prompt: str
    language_switch_note: str
    switch_language_rule: str
    today_note: str
    wrap_up_note: str
    trailer: list[str]
    short_first_sentence: str


@cache
def load_platform_texts() -> PlatformTexts:
    source = (files("kahiye") / "locales" / "platform.json").read_text(encoding="utf-8")
    return PlatformTexts.model_validate_json(source)
