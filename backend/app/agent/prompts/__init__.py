from datetime import date
from pathlib import Path

_DIR = Path(__file__).parent


def load_prompt(name: str, **kwargs: object) -> str:
    """Reads app/agent/prompts/{name}.md and formats it. Prompts are files,
    never inline strings. {today} works in every prompt: without the date the
    model can't say whether a parcel is due today or already late.
    """
    template = (_DIR / f"{name}.md").read_text()
    return template.format(today=f"{date.today():%A %-d %B %Y}", **kwargs)
