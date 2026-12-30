"""@ in a debate reply names who the next concurrent wave calls."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import debate


def test_several_mentions_one_line():
    text = "CHALLENGE #1 @Cursor @Claude: a.py:8 已判空"
    assert debate.mention_bots(text) == ["cursor", "claude"]
    marks = debate.parse_marks(text)
    assert marks[0]["targets"] == ["cursor", "claude"]
    assert marks[0]["target"] == "cursor"


def test_slack_id_and_web_names():
    assert debate.canon_bot("chatgpt-web") == "chatgptweb"
    assert debate.canon_bot("grok") == "grokbot"
    assert debate.canon_bot("Gemini") == "geminiweb"
