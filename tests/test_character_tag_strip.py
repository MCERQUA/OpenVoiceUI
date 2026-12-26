"""A character tag never reaches the shown or spoken text, also when the agent writes it a little wrong."""
import re
from pathlib import Path

SRC = (Path(__file__).resolve().parent.parent / "routes" / "conversation.py").read_text()


def test_every_form_of_a_character_tag_is_taken_out():
    line = next(l for l in SRC.splitlines() if "re.sub(r'\\[(?:DANCE_STOP|DANCE|MOVE)" in l)
    pattern = re.search(r"re\.sub\(r'([^']+)'", line).group(1)
    said = "Sure. [DANCE] [DANCE:funk] [DANCE_STOP] [DANCE_STOP:now] [MOVE:wave] [MOVE] [move:spin] There."
    assert re.sub(r"\s+", " ", re.sub(pattern, "", said, flags=re.IGNORECASE)) == "Sure. There."
    assert re.sub(pattern, "", "[MOVED] [DANCER:x]", flags=re.IGNORECASE) == "[MOVED] [DANCER:x]"
