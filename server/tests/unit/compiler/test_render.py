import pytest

from kahiye.compiler import RenderError, render, render_lenient, template_paths
from kahiye.tenants.browser_calls import unknown_variable

TEMPLATE = "{{ persona.name }} for {{ tenant.brand }}"


def test_strict_mode_raises_on_a_missing_variable():
    with pytest.raises(RenderError, match="'tenant' is undefined"):
        render(TEMPLATE, {"persona": {"name": "Sahayak"}}, strict=True)


def test_lenient_mode_renders_a_missing_variable_as_empty():
    assert render(TEMPLATE, {"persona": {"name": "Sahayak"}}, strict=False) == "Sahayak for "


@pytest.mark.parametrize("strict", [True, False])
def test_a_syntax_error_raises_in_either_mode(strict):
    with pytest.raises(RenderError, match="missing expression"):
        render("{% if %}", {}, strict=strict)


def test_values_are_data_not_templates():
    brand = "{{ persona.name }} {% if %}"
    assert render(TEMPLATE, {"persona": {"name": "Sahayak"}, "tenant": {"brand": brand}}, strict=True) == (
        "Sahayak for {{ persona.name }} {% if %}"
    )


def test_strict_render_names_the_missing_path():
    with pytest.raises(RenderError, match="^vars.plan is undefined$"):
        render("Plan {{ vars.plan }}", {"vars": {}}, strict=True)


def test_lenient_render_uses_the_default_and_warns():
    text, warnings = render_lenient(
        "Plan {{ vars.plan }}, visits {{ vars.visits }}, by {{ persona.name }}.",
        {"vars": {"visits": 3}, "persona": {"name": "Sahayak"}},
        name="instructions",
        defaults={"vars.plan": "basic"},
    )
    assert text == "Plan basic, visits 3, by Sahayak."
    assert warnings == ["template instructions: vars.plan is undefined; used the default"]
    text, warnings = render_lenient("Hi {{ contact.name }}!", {}, name="greeting", defaults={})
    assert (text, warnings) == ("Hi !", ["template greeting: contact.name is undefined; used the default"])
    assert "{{" not in text


@pytest.mark.parametrize(
    "template",
    [
        "{% for i in (1..2000) %}x{% endfor %}",
        "{% for i in (1..750) %}" + "y" * 40 + "{% endfor %}",
        "".join(f"{{% assign a{i} = 1 %}}" for i in range(3000)),
    ],
    ids=["2000-iterations", "30000-characters", "3000-assigns"],
)
@pytest.mark.parametrize("strict", [True, False])
def test_liquid_bounds_raise_render_error(template, strict):
    with pytest.raises(RenderError, match="limit reached"):
        render(template, {}, strict=strict)


def test_template_paths_are_the_global_dotted_paths():
    template = "{{ agent.name }} {% for fact in memory.facts %}{{ fact.text }}{% endfor %} {{ contact.attributes.x }}"
    assert template_paths(template + " {{ agent.name }}") == ["agent.name", "contact.attributes.x", "memory.facts"]
    with pytest.raises(RenderError, match="missing expression"):
        template_paths("{% if %}")


def test_browser_calls_recognise_the_undefined_variable_warning():
    _, warnings = render_lenient("Plan {{ vars.plan_name }}.", {"vars": {}}, name="instructions", defaults={})
    assert unknown_variable(warnings[0], known=set())
    assert not unknown_variable(warnings[0], known={"plan_name"})
    _, others = render_lenient("Hi {{ contact.name }}!", {}, name="greeting", defaults={})
    assert not unknown_variable(others[0], known=set())
