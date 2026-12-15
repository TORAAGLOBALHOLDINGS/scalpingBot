"""OCC option symbology (OSI) parsing and formatting.

Canonical 21-character OSI form: ``ROOT`` left-justified and space-padded to 6 chars, then
``YYMMDD``, ``C``/``P``, and the strike * 1000 as 8 zero-padded digits, e.g.
``"SPY   260619C00550000"`` (tastytrade uses this padded form). A compact form without padding
(``"SPY260619C00550000"``) is also accepted on input.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from scalper.options.domain.enums import OptionRight

_OCC_RE = re.compile(r"^(?P<root>[A-Z0-9.]{1,6})\s*(?P<ymd>\d{6})(?P<cp>[CP])(?P<strike>\d{8})$")
_STRIKE_SCALE = Decimal(1000)


class InvalidOccSymbol(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class OccSymbol:
    root: str
    expiration: date
    right: OptionRight
    strike: Decimal

    @classmethod
    def parse(cls, raw: str) -> OccSymbol:
        text = raw.strip().upper()
        m = _OCC_RE.match(text)
        if m is None:
            raise InvalidOccSymbol(f"not an OCC option symbol: {raw!r}")
        ymd = m.group("ymd")
        try:
            exp = date(2000 + int(ymd[:2]), int(ymd[2:4]), int(ymd[4:6]))
        except ValueError:
            raise InvalidOccSymbol(f"invalid expiration in OCC symbol: {raw!r}") from None
        strike = Decimal(int(m.group("strike"))) / _STRIKE_SCALE
        if strike <= 0:
            raise InvalidOccSymbol(f"non-positive strike in OCC symbol: {raw!r}")
        right = OptionRight.CALL if m.group("cp") == "C" else OptionRight.PUT
        return cls(m.group("root"), exp, right, strike.normalize())

    def _body(self) -> str:
        scaled = self.strike * _STRIKE_SCALE
        if scaled != scaled.to_integral_value():
            raise InvalidOccSymbol(f"strike {self.strike} has more than 3 decimals")
        cp = "C" if self.right is OptionRight.CALL else "P"
        return f"{self.expiration:%y%m%d}{cp}{int(scaled):08d}"

    def padded(self) -> str:
        """21-char OSI form used by tastytrade REST (``'SPY   260619C00550000'``)."""
        return f"{self.root:<6}{self._body()}"

    def compact(self) -> str:
        return f"{self.root}{self._body()}"

    def days_to_expiration(self, today: date) -> int:
        return (self.expiration - today).days
