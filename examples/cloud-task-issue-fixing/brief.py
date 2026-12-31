"""The source package rendered for the author, with the run's solver and ship rule beside it."""

from collections.abc import Callable
from pathlib import Path

from checks import Policy

from minicomb.components import prompts

_read_prompt = prompts(Path(__file__).parent / "prompts")
REQUIRED = (
    "seed_id",
    "source",
    "mechanisms",
    "invariants",
    "failure_modes",
    "opportunities",
    "approximation",
    "limitations",
)


def prompt(name: str, **values: object) -> str:
    return _read_prompt(name, **values).removesuffix("\n")


def missing_fields(report: dict) -> list[str]:
    """The fields that the brief and the record have, and this report lacks."""
    missing = {name for name in REQUIRED if name not in report}
    if not isinstance(report.get("opportunities"), list) or not report["opportunities"]:
        missing.add("opportunities[0]")
    source = report["source"] if isinstance(report.get("source"), dict) else {}
    missing |= {f"source.{name}" for name in ("title", "canonical_url") if not source.get(name)}
    return sorted(missing)


def render_brief(report: dict, policy: Policy) -> str:
    source, approximation = report["source"], report["approximation"]
    return prompt(
        "brief",
        title=source["title"],
        seed_id=report["seed_id"],
        canonical_url=source["canonical_url"],
        source_type=source.get("source_type", ""),
        revision=source.get("revision", ""),
        solver_model=policy.solver_model,
        solver_agent=policy.solver_agent,
        solver_effort=f" at effort {policy.solver_effort}" if policy.solver_effort else "",
        solver_timeout_s=policy.solver_timeout_s,
        trials=policy.trials,
        ceiling=policy.pass_ceiling,
        max_probes=policy.max_rounds,
        mechanisms=_bullets(report["mechanisms"], lambda m: f"**{m.get('name', '')}** — {m.get('description', '')}"),
        invariants=_bullets(report["invariants"], lambda i: f"*{i.get('kind', '')}* — {i.get('statement', '')}"),
        failure_modes=_bullets(
            report["failure_modes"],
            lambda f: f"**{f.get('name', '')}** — {f.get('trigger', '')} Consequence: {f.get('consequence', '')}",
        ),
        opportunities="\n\n".join(_opportunity(row) for row in report["opportunities"]),
        retained=_bullets(approximation.get("retained", [])),
        changed=_bullets(approximation.get("changed", [])),
        dropped=_bullets(approximation.get("dropped", [])),
        limitations=_bullets(report["limitations"]),
        archetypes_declined=_bullets(
            report.get("archetypes_declined", []), lambda a: f"{a.get('archetype', '')} — {a.get('reason', '')}"
        ),
    )


def _opportunity(row: dict) -> str:
    coupled = row.get("coupled_obligations", {})
    case = coupled.get("discriminating_case", {})
    names = ("obligation_a", "obligation_b", "tension", "tension_after_port", "naive_policy")
    return prompt(
        "opportunity",
        **{name: row.get(name, "") for name in ("title", "opportunity_id", "problem", "interface")},
        **{name: coupled.get(name, "") for name in (*names, "source_primitive_observation")},
        case_setup=case.get("setup", ""),
        case_perturbation=case.get("perturbation", ""),
        case_correct=case.get("correct_observation", ""),
        case_naive=case.get("naive_observation", ""),
        aws_mapping=_bullets(
            row.get("aws_mapping", []),
            lambda m: (
                f"**{m.get('role', '')}** — {m.get('service', '')}: {m.get('primitive', '')} "
                f"(capabilities: {', '.join(m.get('capabilities', []))})"
            ),
        ),
        defeated_shortcuts=_bullets(
            row.get("defeated_shortcuts", []),
            lambda s: (
                f"**{s.get('shortcut', '')}** — it would pass because {s.get('why_it_would_pass', '')} "
                f"The harness blocks it: {s.get('harness_blocks_it', '')}"
            ),
        ),
        parameters=_bullets(
            row.get("parameters", []),
            lambda p: f"`{p.get('name', '')}` = {p.get('value', '')} — {p.get('rationale', '')}",
        ),
        generator_guidance=_bullets(row.get("generator_guidance", [])),
        non_goals=_bullets(row.get("non_goals", [])),
    )


def _bullets(items: list, render: Callable[[dict], str] = str) -> str:
    return "\n".join(f"- {render(item)}" for item in items) or "- none"
