"""Copies corrections made in the console into eval/dataset/corrections.jsonl,
so they can be run and kept in git. Cases already in the file stay, even after
`make seed` has emptied the database.

    make corrections                                  # export
    make eval ARGS="--dataset corrections"            # run them
"""

import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import select

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.db.session import async_session_factory, engine  # noqa: E402
from app.models import Correction  # noqa: E402

OUT = Path(__file__).resolve().parent / "dataset" / "corrections.jsonl"


def merge(existing: str, cases: list[dict]) -> str:
    """One line per case id; a newer correction replaces the older one."""
    by_id = {c["id"]: c for c in map(json.loads, filter(str.strip, existing.splitlines()))}
    by_id |= {c["id"]: c for c in cases}
    return "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in by_id.values())


async def main() -> None:
    async with async_session_factory() as session:
        cases = list((await session.execute(
            select(Correction.eval_case).order_by(Correction.id)
        )).scalars())
    await engine.dispose()
    text = merge(OUT.read_text() if OUT.exists() else "", cases)
    OUT.write_text(text)
    print(f"{len(cases)} corrections read, {len(text.splitlines())} cases in {OUT.name}")


if __name__ == "__main__":
    asyncio.run(main())
