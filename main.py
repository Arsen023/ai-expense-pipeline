"""Expense pipeline: claims.csv + PDF documents -> results.csv"""
import argparse
import csv
import hashlib
import logging
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from dotenv import load_dotenv

from extractor import ExtractionFailed, Extractor, ServiceStopped
from models import Category, Claim, Decision, Extraction, Result
from policy import decide, money

log = logging.getLogger("pipeline")
ROOT = Path(__file__).parent


def load_claims(path: Path) -> list[Claim]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        return [Claim.model_validate(row) for row in csv.DictReader(file)]


def find_duplicates(hashes: dict[int, str],
                    docs: dict[int, Extraction]) -> dict[int, list[int]]:
    """Same file content, or the same vendor and document number in different files."""
    groups: dict[tuple, set[int]] = defaultdict(set)
    for claim_id, digest in hashes.items():
        groups[("file", digest)].add(claim_id)
    for claim_id, doc in docs.items():
        if doc.document_number:
            key = tuple(re.sub(r"\W", "", text).lower()
                        for text in (doc.vendor, doc.document_number))
            groups[key].add(claim_id)

    others: dict[int, set[int]] = defaultdict(set)
    for ids in groups.values():
        for claim_id in ids:
            others[claim_id] |= ids - {claim_id}
    return {claim_id: sorted(ids) for claim_id, ids in others.items() if ids}


def needs_person(claim: Claim, problem: str) -> Result:
    return Result(
        id=claim.id, category=Category.OTHER, amount_eur=money(claim.amount_eur),
        decision=Decision.MANUAL_REVIEW,
        reasoning=f"The document was not processed automatically ({problem}). "
                  "Check the whole claim by hand.",
    )


def save_results(path: Path, results: list[Result]) -> None:
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["id", "category", "amount_eur", "decision", "reasoning"])
        for r in results:
            writer.writerow([r.id, r.category.value, f"{r.amount_eur:.2f}",
                             r.decision.value, " ".join(r.reasoning.split())])


def run(claims: list[Claim], documents: Path, extractor) -> tuple[list[Result], bool]:
    """Read all documents first, then decide: duplicates need the full picture."""
    docs: dict[int, Extraction] = {}
    hashes: dict[int, str] = {}
    problems: dict[int, str] = {}
    stopped = None

    for number, claim in enumerate(claims, 1):
        log.info("[%d/%d] claim %d: %s", number, len(claims), claim.id, claim.document)
        try:
            pdf = (documents / claim.document).read_bytes()
        except OSError:
            problems[claim.id] = "the file is missing or cannot be opened"
            continue
        hashes[claim.id] = hashlib.sha256(pdf).hexdigest()
        if stopped:
            problems[claim.id] = "the AI service was not available"
            continue
        try:
            docs[claim.id] = extractor.extract(claim, pdf)
        except ExtractionFailed as exc:
            log.error("  failed: %s", exc)
            problems[claim.id] = "the AI service could not read it"
        except ServiceStopped as exc:
            log.error("  AI service stopped: %s", exc)
            stopped = exc
            problems[claim.id] = "the AI service was not available"

    duplicates = find_duplicates(hashes, docs)
    results = [
        decide(claim, docs[claim.id], duplicates.get(claim.id, []))
        if claim.id in docs else needs_person(claim, problems[claim.id])
        for claim in claims
    ]
    return results, not problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--claims", type=Path, default=ROOT / "claims.csv")
    parser.add_argument("--documents", type=Path, default=ROOT / "documents")
    parser.add_argument("--policy", type=Path, default=ROOT / "policy.md")
    parser.add_argument("--output", type=Path, default=ROOT / "results.csv")
    args = parser.parse_args()

    sys.stderr.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    for name in ("pipeline", "extractor"):
        logging.getLogger(name).setLevel(logging.INFO)

    load_dotenv(ROOT / ".env")
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        log.error("GEMINI_API_KEY is not set. Copy .env.example to .env and add your key.")
        return 2

    extractor = Extractor(
        api_key=api_key,
        model=os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest"),
        rpm=int(os.getenv("REQUESTS_PER_MINUTE", "12")),
        policy=args.policy.read_text("utf-8"),
        cache_dir=ROOT / ".cache",
    )
    results, complete = run(load_claims(args.claims), args.documents, extractor)
    save_results(args.output, results)

    counts = Counter(r.decision.value for r in results)
    log.info("Saved %d results to %s: %s", len(results), args.output, dict(counts))
    if not complete:
        log.warning("Some claims were not processed. Run again to retry only those.")
    return 0 if complete else 1


if __name__ == "__main__":
    sys.exit(main())
