"""Local stand-in for Model Armor (gates G5 and G7). Phase 6 replaces it.

It is a test double, not a content filter: it flags a text only if it contains FLAG_MARKER and
reports "no verdict" if it contains UNAVAILABLE_MARKER. Like the real adapter it never turns an
error into a pass.
"""

from core.errors import ScreeningUnavailableError

FLAG_MARKER = "[[flag]]"
UNAVAILABLE_MARKER = "[[screen-unavailable]]"


class LocalStubScreener:
    async def screen_prompt(self, text: str) -> bool:
        return self._screen(text)

    async def screen_response(self, text: str) -> bool:
        return self._screen(text)

    @staticmethod
    def _screen(text: str) -> bool:
        if UNAVAILABLE_MARKER in text:
            raise ScreeningUnavailableError
        return FLAG_MARKER not in text
