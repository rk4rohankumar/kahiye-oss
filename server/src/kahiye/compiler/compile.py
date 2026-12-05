from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from kahiye.compiler.fixed_texts import (
    CACHED_KEYS,
    TextInputs,
    disclosure_template,
    disclosure_template_version,
    effective_recording,
    fixed_text_cache_key,
    render_fixed_texts,
    spoken,
    text_namespace,
)
from kahiye.compiler.hours import targets_in_hours
from kahiye.compiler.nodes import (
    CALL_CONNECTED,
    MAX_CANDIDATES,
    Builtins,
    builtins_for,
    candidate_node,
    go_spec,
    identity_check,
    known,
    platform_note_text,
    save_answers_spec,
    take_message_node,
    verify_identity_node,
)
from kahiye.compiler.render import render, render_lenient
from kahiye.compiler.texts import PlatformTexts
from kahiye.compiler.variables import build_namespace, system_vars, timezone_for, vars_layer
from kahiye.contracts import (
    AgentConfig,
    CalleeContext,
    CompiledCall,
    Direction,
    Faults,
    Locale,
    PersonaConfig,
    TurnProfile,
    config_hash,
)
from kahiye.contracts.agent import TransferTarget
from kahiye.contracts.common import HAIKU, SONNET
from kahiye.contracts.compiled import (
    FLOW_INTERNAL,
    CallInfo,
    CompiledTurnProfile,
    CompliancePlan,
    Extraction,
    FixedText,
    FlowNode,
    FlowPlan,
    LanguagePlan,
    LlmParams,
    LlmPlan,
    PhraseSet,
    Policies,
    PolicyEscalation,
    PolicyIdentity,
    PolicyOpening,
    PolicyTransfer,
    PolicyTransferTarget,
    PolicyVoicemail,
    Providers,
    SttPlan,
    TaskMessage,
    ToolSpec,
    Versions,
)

SIMPLE_TOOLS = ("transfer_to_human", "switch_language")


class FaultsNotAllowed(ValueError):
    pass


OverrideRefused = FaultsNotAllowed


@dataclass(frozen=True)
class CompileInputs:
    call_id: UUID
    tenant_id: UUID
    direction: Direction
    is_test: bool
    agent_name: str
    agent_version_id: UUID | None
    agent: AgentConfig
    persona_version_id: UUID
    persona: PersonaConfig
    brand: Mapping[Locale, str]
    legal_name: str
    constants: Mapping[str, str | int | float | bool]
    recording_default: Literal["on", "off"]
    platform: PlatformTexts
    turn_profile: TurnProfile
    turn_profile_override: TurnProfile | None
    faults_allowed: bool
    faults: Faults | None
    sonnet5_live_thinking: Literal["disabled", "adaptive_low"]
    ready_audio: Mapping[str, str]
    now: datetime
    agent_draft_revision: int | None
    callee: CalleeContext
    request_variables: Mapping[str, str | int | float | bool]
    tenant_timezone: str
    escalation_phrases: Mapping[Locale, Sequence[str]]
    visible_attributes: frozenset[str] | None = None
    rule_variables: Mapping[str, str | int | float | bool] = field(default_factory=dict)
    ruleset_version: int | None = None


@dataclass(frozen=True)
class CompileResult:
    compiled: CompiledCall
    warnings: list[str]


@dataclass
class _Lenient:
    defaults: Mapping[str, Any]
    warnings: list[str] = field(default_factory=list)

    def __call__(self, template: str, namespace: Mapping[str, Any], name: str) -> str:
        text, warnings = render_lenient(template, namespace, name=name, defaults=self.defaults)
        self.warnings += warnings
        return text


def _turn_profile(inputs: CompileInputs) -> CompiledTurnProfile:
    profile = inputs.turn_profile
    if inputs.turn_profile_override is not None:
        override = inputs.turn_profile_override
        profile = override.model_copy(update={"name": override.name.removesuffix("+override") + "+override"})
    return CompiledTurnProfile(name=profile.name, version=profile.version, config=profile, hash=config_hash(profile))


def _llm(inputs: CompileInputs) -> LlmPlan:
    llm = inputs.agent.llm
    sonnet = LlmParams(model=SONNET, max_tokens=llm.max_tokens, effort="low", thinking=inputs.sonnet5_live_thinking)
    if llm.model == SONNET:
        return LlmPlan(primary=sonnet, fallbacks=[LlmParams(model=HAIKU, max_tokens=llm.max_tokens)])
    primary = LlmParams(model=llm.model, max_tokens=llm.max_tokens, temperature=llm.temperature)
    return LlmPlan(primary=primary, fallbacks=[sonnet])


def _languages(inputs: CompileInputs) -> tuple[Locale, list[Locale], list[str]]:
    agent, language = inputs.agent, inputs.callee.language
    allowed = [locale for locale in agent.languages.allowed if locale in inputs.persona.voice_by_language]
    if language is None or language in allowed:
        return language or agent.languages.default, allowed, []
    default = agent.languages.default
    return default, allowed, [f"callee language {language} is not voiced; pinned {default}"]


def _role_message(
    inputs: CompileInputs,
    namespace: dict[str, Any],
    locale: Locale,
    turn: TurnProfile,
    lenient: _Lenient,
    *,
    switching: bool,
) -> str:
    platform, agent = inputs.platform, inputs.agent
    tone = lenient(inputs.persona.tone, namespace, "persona.tone")
    persona = lenient(
        platform.persona_block, namespace | {"persona": namespace["persona"] | {"tone": tone}}, "persona_block"
    )
    parts = [spoken(persona), platform.address_styles[inputs.persona.address_style]]
    gender = platform.voice_genders.get(inputs.persona.voice_by_language[locale].speaker)
    if gender is not None and any(allowed.startswith("hi-") for allowed in agent.languages.allowed):
        parts.append(platform.persona_genders[gender])
    parts.append(lenient(agent.instructions, namespace, "instructions").strip())
    if agent.flow is not None:
        steps = [f"- {step}" for step in agent.flow.nodes]
        parts.append("\n".join([platform.step_overview_heading, *steps, platform.step_rules]))
    elif agent.goals:
        goals = [f"- {spoken(lenient(goal.text, namespace, f'goals.{goal.id}'))}" for goal in agent.goals]
        parts.append("\n".join([platform.goals_heading, *goals]))
    if platform.today_note:
        tz = timezone_for(inputs.callee, inputs.tenant_timezone)
        today = {"weekday": namespace["system"]["weekday"], "date": namespace["system"]["date"], "timezone": tz.key}
        parts.append(render(platform.today_note, today, strict=True))
    rules = platform.locales[locale].language_rules
    trailer = platform.trailer
    if turn.reply is not None and turn.reply.short_first_sentence:
        trailer = [*trailer, platform.short_first_sentence]
    parts += [platform.end_call_task, rules.get(agent.languages.code_switch, rules["none"])]
    if switching:
        parts.append(platform.switch_language_rule)
    parts.append("\n".join(trailer))
    return "\n\n".join(parts)


def _backchannels(inputs: CompileInputs, turn: TurnProfile, locale: Locale) -> list[str]:
    starts = turn.user_turn_strategies.start
    if any(start.type == "min_words" and start.ignore == "backchannels" for start in starts):
        return inputs.platform.locales[locale].backchannels
    return []


def _fixed_texts(inputs: CompileInputs, text_inputs: TextInputs, allowed: list[Locale]) -> dict[str, Any]:
    texts: dict[str, Any] = {}
    for locale in allowed:
        voice = inputs.persona.voice_by_language[locale]
        rendered = render_fixed_texts(text_inputs, inputs.platform, locale)
        texts[locale] = {
            key: FixedText(
                text=text,
                audio_key=inputs.ready_audio.get(fixed_text_cache_key(text, locale, voice))
                if key in CACHED_KEYS
                else None,
            )
            for key, text in rendered.items()
        }
    return texts


def _policies(
    inputs: CompileInputs,
    recording: bool,
    pinned: Locale,
    allowed: list[Locale],
    targets: list[TransferTarget],
    turn: TurnProfile,
) -> Policies:
    agent, locales = inputs.agent, inputs.platform.locales
    escalation = {
        locale: list(
            dict.fromkeys(
                [
                    *locales[locale].phrases.escalation,
                    *inputs.escalation_phrases.get(locale, ()),
                    *agent.escalation.extra_phrases.get(locale, ()),
                ]
            )
        )
        for locale in allowed
    }
    opener = turn.outbound_opener
    mode = agent.opening.mode or (opener.mode if inputs.direction == "outbound" else "agent_first")
    return Policies(
        recording=recording,
        identity=PolicyIdentity(check=identity_check(agent), on_denied=agent.identity.on_denied),
        voicemail=PolicyVoicemail(action=agent.voicemail.action),
        transfer=PolicyTransfer(
            targets=[PolicyTransferTarget(label=t.label, e164=t.e164, urgent=t.urgent) for t in targets]
        ),
        escalation=PolicyEscalation(
            phrases=escalation, enabled=agent.escalation.enabled, warm_transfer=agent.escalation.warm_transfer
        ),
        opt_out=PhraseSet(phrases={locale: locales[locale].phrases.opt_out for locale in allowed}),
        decline_recording=PhraseSet(phrases={locale: locales[locale].phrases.decline_recording for locale in allowed}),
        limits=agent.limits,
        faults=inputs.faults,
        backchannels=_backchannels(inputs, turn, pinned),
        opening=PolicyOpening(
            mode=mode, wait_s=agent.opening.wait_s if agent.opening.wait_s is not None else opener.wait_s
        ),
    )


def _first_name(person: CalleeContext) -> str:
    return person.first_name or (person.name or "").partition(" ")[0]


def _candidates(callee: CalleeContext) -> list[CalleeContext]:
    if not (callee.ambiguous and callee.candidates):
        return [callee]
    return [callee.model_copy(update=candidate.model_dump()) for candidate in callee.candidates[:MAX_CANDIDATES]]


def _body(
    inputs: CompileInputs,
    namespace: Mapping[str, Any],
    builtins: Builtins,
    lenient: _Lenient,
    *,
    rename: Callable[[str], str],
    head: list[str],
    opener: TaskMessage | None,
    pre_identity: bool,
) -> dict[str, FlowNode]:
    agent = inputs.agent

    def first(parts: list[str]) -> list[TaskMessage]:
        content = [*head, *parts, *([CALL_CONNECTED] if opener else [])]
        messages = [TaskMessage(role="user", content="\n\n".join(content))] if content else []
        return [*messages, opener] if opener else messages

    if agent.flow is None:
        collect = [field for field in agent.fields if field.collect_in_call]
        functions = [*builtins_for(builtins, SIMPLE_TOOLS), *([save_answers_spec(collect)] if collect else [])]
        return {rename("main"): FlowNode(task_messages=first([]), functions=functions, pre_identity=pre_identity)}
    fields, initial = {field.key: field for field in agent.fields}, agent.flow.initial
    nodes = {}
    for step_id, step in sorted(agent.flow.nodes.items(), key=lambda item: item[0] != initial):
        note = platform_note_text("node", lenient(step.instructions, namespace, f"flow.{step_id}").strip())
        messages = first([note]) if step_id == initial else [TaskMessage(role="user", content=note)]
        exits = [go_spec(exit, exit.to if exit.to == "take_message" else rename(exit.to)) for exit in step.exits]
        functions = [*builtins_for(builtins, step.tools), *exits]
        if step.fields:
            functions.append(save_answers_spec(fields[key] for key in step.fields))
        nodes[rename(step_id)] = FlowNode(
            task_messages=messages,
            functions=functions,
            context_strategy=step.context_strategy,
            pre_identity=pre_identity,
        )
    return nodes


def _nodes(
    inputs: CompileInputs,
    namespace: dict[str, Any],
    texts: Mapping[str, FixedText],
    builtins: Builtins,
    identity: PolicyIdentity,
    lenient: _Lenient,
) -> tuple[str, dict[str, FlowNode]]:
    agent, callee = inputs.agent, inputs.callee
    opener = TaskMessage(role="assistant", content=f"{texts['disclosure'].text} {texts['greeting'].text}")
    entry = agent.flow.initial if agent.flow else "main"
    steps = agent.flow.nodes.values() if agent.flow else ()
    take_message = any(exit.to == "take_message" for step in steps for exit in step.exits)
    vars_ = vars_layer(agent, callee, inputs.request_variables, inputs.rule_variables)

    def scope(person: CalleeContext) -> dict[str, Any]:
        return build_namespace(namespace, callee=person, vars_=vars_, visible_attributes=inputs.visible_attributes)

    def context(scoped: Mapping[str, Any]) -> list[str]:
        if not agent.post_identity_context.strip():
            return []
        text = lenient(agent.post_identity_context, scoped, "post_identity_context").strip()
        return [platform_note_text("callee_context", text)]

    if not ((identity.check == "name_confirm" and known(callee)) or callee.ambiguous):
        head = context(scope(callee)) if known(callee) else []
        nodes = _body(
            inputs, namespace, builtins, lenient, rename=lambda name: name, head=head, opener=opener, pre_identity=True
        )
        initial = entry
    else:
        candidates = _candidates(callee)
        count, nodes = len(candidates), {}
        for index, candidate in enumerate(candidates, 1):
            scoped = scope(candidate)
            nodes |= _body(
                inputs,
                scoped,
                builtins,
                lenient,
                rename=lambda name, index=index: candidate_node(name, index, count),
                head=context(scoped),
                opener=None,
                pre_identity=False,
            )
        honorific = inputs.persona.honorifics.get(namespace["system"]["locale"])
        names = " or ".join(name for name in map(_first_name, candidates) if name)
        task = lenient(
            inputs.platform.verify_identity_task,
            {"callee": {"names": names, "honorific": honorific.text if honorific else ""}},
            "verify_identity_task",
        )
        take_message = take_message or identity.on_denied == "take_message"
        entries = [candidate_node(entry, index, count) for index in range(1, count + 1)]
        verify = verify_identity_node(task, opener, entries, identity.on_denied == "take_message", builtins)
        nodes, initial = {"verify_identity": verify, **nodes}, "verify_identity"
    if take_message:
        nodes["take_message"] = take_message_node(
            inputs.platform.take_message_task, texts["take_message_prompt"].text, builtins
        )
    return initial, nodes


def _tools(nodes: Mapping[str, FlowNode]) -> list[ToolSpec]:
    offered = (function.name for node in nodes.values() for function in node.functions)
    names = dict.fromkeys(name for name in offered if name not in FLOW_INTERNAL and not name.startswith("go_"))
    return [ToolSpec(name=name, kind="builtin") for name in names]


def compile_plan(inputs: CompileInputs) -> CompileResult:
    if (inputs.faults is not None or inputs.turn_profile_override is not None) and not inputs.faults_allowed:
        raise FaultsNotAllowed(
            "faults and turn_profile_override are allowed only on dev, test or internal-tenant calls"
        )
    agent, persona, platform, callee = inputs.agent, inputs.persona, inputs.platform, inputs.callee
    pinned, allowed, warnings = _languages(inputs)
    targets = targets_in_hours(agent.transfer.targets, inputs.now, ZoneInfo(inputs.tenant_timezone))
    recording = effective_recording(agent, inputs.recording_default)
    text_inputs = TextInputs(
        agent=agent,
        agent_name=inputs.agent_name,
        persona=persona,
        brand=inputs.brand,
        legal_name=inputs.legal_name,
        constants=inputs.constants,
        recording=recording,
        human_offer=agent.tools.builtins.transfer_to_human and bool(targets),
        system=system_vars(inputs.now, timezone_for(callee, inputs.tenant_timezone), inputs.direction, pinned),
        callee_first_name="" if callee.ambiguous else _first_name(callee),
    )
    fixed_texts = _fixed_texts(inputs, text_inputs, allowed)
    texts = fixed_texts[pinned]
    lenient = _Lenient(defaults={f"vars.{v.key}": v.default for v in agent.variables if v.default is not None})
    namespace = text_namespace(text_inputs, platform, pinned)
    turn = _turn_profile(inputs)
    policies = _policies(inputs, recording, pinned, allowed, targets, turn.config)
    builtins = Builtins(
        escalate=policies.escalation.enabled,
        decline_recording=recording,
        transfer_labels=tuple(t.label for t in policies.transfer.targets)
        if agent.tools.builtins.transfer_to_human
        else (),
        switch_locales=tuple(allowed) if agent.tools.builtins.switch_language and len(allowed) > 1 else (),
    )
    initial, nodes = _nodes(inputs, namespace, texts, builtins, policies.identity, lenient)
    compiled = CompiledCall(
        call=CallInfo(
            id=inputs.call_id,
            tenant_id=inputs.tenant_id,
            direction=inputs.direction,
            is_test=inputs.is_test,
            contact_id=callee.contact_id,
            candidates=[c.contact_id for c in callee.candidates if c.contact_id is not None],
        ),
        versions=Versions(
            agent_version_id=inputs.agent_version_id,
            agent_draft_revision=inputs.agent_draft_revision,
            persona_version_id=inputs.persona_version_id,
            ruleset_version=inputs.ruleset_version,
        ),
        language=LanguagePlan(pinned=pinned, allowed=allowed, code_switch=agent.languages.code_switch),
        fixed_texts=fixed_texts,
        flow=FlowPlan(
            role_message=_role_message(
                inputs, namespace, pinned, turn.config, lenient, switching=bool(builtins.switch_locales)
            ),
            initial_node=initial,
            nodes=nodes,
        ),
        tools=_tools(nodes),
        providers=Providers(
            stt=SttPlan(language_code=pinned, prompt=agent.stt.prompt),
            tts={locale: persona.voice_by_language[locale] for locale in allowed},
            llm=_llm(inputs),
        ),
        turn_profile=turn,
        policies=policies,
        extraction=Extraction(fields=agent.fields, outcomes=agent.outcomes),
        compliance=CompliancePlan(
            disclosure_template_version=disclosure_template_version(disclosure_template(text_inputs, platform, pinned)),
            recording=recording,
            purpose=agent.purpose,
        ),
    )
    return CompileResult(compiled=compiled, warnings=warnings + lenient.warnings)


def compile_call(inputs: CompileInputs) -> CompiledCall:
    return compile_plan(inputs).compiled
