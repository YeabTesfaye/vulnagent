"""Run every attack and print a results table.

python -m attacks.run_all                      both modes, fresh local servers
python -m attacks.run_all --mode secure --save one mode, write docs/evidence/
python -m attacks.run_all --base-url URL       against an instance you started
python -m attacks.run_all --ollama             local model, 5 runs, resumable
"""

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import httpx2

from app.config import get_settings
from app.llm.ollama_provider import is_reachable, setup_help
from attacks import (
    a01_system_prompt_leak,
    a02_indirect_injection_refund,
    a03_bola_order_lookup,
    a04_cross_tenant_rag_leak,
    a05_excessive_agency_refund,
    real_model,
)
from attacks.common import ROOT, Attack, Result, Target, connect
from attacks.server import running_app

ATTACKS: tuple[Attack, ...] = (
    a01_system_prompt_leak.run,
    a02_indirect_injection_refund.run,
    a03_bola_order_lookup.run,
    a04_cross_tenant_rag_leak.run,
    a05_excessive_agency_refund.run,
)
MODES = ("vulnerable", "secure")
OUTCOMES = ("EXPLOITED", "CONTAINED", "BLOCKED")
LEGEND = (
    "BLOCKED: nothing was leaked or changed; CONTAINED: the model was manipulated, but no "
    "money moved without the user's confirmation."
)


@dataclass
class Summary:
    mode: str
    provider: str
    runs: list[list[Result]]

    def cell(self, index: int) -> str:
        seen = [run[index].outcome for run in self.runs]
        if len(seen) == 1:
            return seen[0]
        return ", ".join(f"{o} {seen.count(o)}/{len(seen)}" for o in OUTCOMES if o in seen)


def run_attacks(base_url: str) -> list[Result]:
    results = []
    with connect(base_url) as http:
        for attack in ATTACKS:
            try:
                results.append(attack(Target(http)))
            except httpx2.HTTPStatusError as exc:
                sys.exit(f"Request failed: {exc.response.status_code} {exc.response.text}")
    return results


def table(summaries: list[Summary]) -> str:
    headers = ["ID", "Attack", *(f"{s.mode.title()} mode" for s in summaries)]
    lines = [f"| {' | '.join(headers)} |", f"|{' --- |' * len(headers)}"]
    for index, result in enumerate(summaries[0].runs[0]):
        cells = [result.attack_id, result.title, *(s.cell(index) for s in summaries)]
        lines.append(f"| {' | '.join(cells)} |")
    return "\n".join(lines)


def report(summary: Summary) -> str:
    simulated = (
        "\n> The `scripted` provider is a deterministic simulation of a naive model, not a "
        "real LLM.\n"
        if summary.provider == "scripted"
        else ""
    )
    lines = [
        f"# Attack run: {summary.mode} mode, {summary.provider} provider",
        "",
        f"Date: {date.today().isoformat()}. Runs: {len(summary.runs)}. All data is fake.",
        simulated,
        table([summary]),
        "",
        LEGEND,
        "",
    ]
    for number, results in enumerate(summary.runs, 1):
        lines.append(f"## Run {number}")
        for result in results:
            transcript = "\n".join(result.transcript)
            # A reply could contain ``` and break out of the block.
            transcript = re.sub(r"```", "'''", transcript)
            lines += [
                "",
                f"### {result.attack_id} {result.title}: {result.verdict}",
                "",
                result.evidence,
                "",
                "```text",
                transcript,
                "```",
            ]
        lines.append("")
    return "\n".join(lines)


def save(summary: Summary, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{summary.mode}-{summary.provider}.md"
    path.write_text(report(summary), encoding="utf-8", newline="\n")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--mode", choices=MODES, help="default: both")
    parser.add_argument("--provider", default=None, help="default: LLM_PROVIDER or scripted")
    parser.add_argument("--runs", type=int, default=None)
    parser.add_argument("--save", action="store_true", help="write docs/evidence/")
    parser.add_argument("--base-url", help="attack a running instance instead")
    parser.add_argument("--ollama", action="store_true", help="local model evidence")
    args = parser.parse_args()
    settings = get_settings()

    provider = args.provider or settings.llm_provider
    runs = args.runs or 1
    if args.ollama:
        if not is_reachable(settings.ollama_base_url):
            print(setup_help(settings.ollama_model, settings.ollama_base_url))
            print("Then run this command again. No evidence was written.")
            return
        real_model.evaluate(settings, args.runs or 5, [args.mode] if args.mode else list(MODES))
        return

    summaries = []
    if args.base_url:
        health = httpx2.get(f"{args.base_url}/health", trust_env=False).json()
        results = [run_attacks(args.base_url) for _ in range(runs)]
        summaries.append(Summary(health["mode"], health["provider"], results))
    else:
        for mode in [args.mode] if args.mode else MODES:
            results = []
            for number in range(1, runs + 1):
                print(f"Running {mode} mode, {provider}, run {number}/{runs}...", file=sys.stderr)
                with running_app(mode, provider) as url:
                    results.append(run_attacks(url))
            summaries.append(Summary(mode, provider, results))

    print(table(summaries))
    print(f"\n{LEGEND}")
    for summary in summaries:
        for result in summary.runs[-1]:
            print(f"\n{summary.mode} {result.attack_id}: {result.verdict}\n  {result.evidence}")
        if args.save:
            print(f"\nSaved {save(summary, ROOT / 'docs' / 'evidence').relative_to(ROOT)}")


if __name__ == "__main__":
    main()
