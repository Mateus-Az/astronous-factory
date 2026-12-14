"""Turns the summary document into short readable text. No decisions here."""

from typing import Any


def render_summary(summary: dict[str, Any]) -> str:
    lines = [f"Cycle (first start to done), minutes: {_spread_text(summary['cycle_minutes'])}"]
    if summary["time_split_pct"]:
        lines.append(
            "Where the time goes: " + ", ".join(f"{k} {v}%" for k, v in summary["time_split_pct"].items())
        )
    lines += [_stage_line(stage, row) for stage, row in summary["by_stage"].items()]
    bottleneck = summary["bottleneck"]
    lines.append(
        "Bottleneck: " + (f"{bottleneck['stage']}: {bottleneck['reason']}" if bottleneck else "none")
    )
    quality = summary["quality"]
    first_pass = "-" if quality["first_pass_pct"] is None else f"{quality['first_pass_pct']}%"
    rework = "-" if quality["rework_pct"] is None else f"{quality['rework_pct']}%"
    build_cost = (
        "-"
        if quality["build_minutes_per_delivery"] is None
        else f"{quality['build_minutes_per_delivery']} min/delivery"
    )
    lines.append(
        f"Quality: first pass {first_pass}, rework {rework}, "
        f"throughput {quality['throughput_per_hour']}/h, build cost {build_cost}"
    )
    lines.append(f"Delivery to integration, minutes: {_spread_text(summary['integration_wait_minutes'])}")
    if summary["warnings"] or summary["discarded"] or summary["incomplete"]:
        lines.append(
            f"Attention: {len(summary['warnings'])} warning(s), {summary['discarded']} discarded stay(s), "
            f"{summary['incomplete']} item(s) without history"
        )
    return "\n".join(lines)


def _spread_text(spread: dict[str, Any]) -> str:
    if spread["n"] == 0:
        return "no data"
    text = f"n={spread['n']} p50={spread['p50']} p75={spread['p75']} p90={spread['p90']}"
    return text + (" [small sample]" if spread.get("small_sample") else "")


def _stage_line(stage: str, row: dict[str, Any]) -> str:
    return (
        f"  {stage:<16} n={row['n']:<4} p50={row.get('p50', '-')} p90={row.get('p90', '-')} "
        f"open={row['open_count']} (oldest {row['oldest_open_minutes']} min)"
    )
