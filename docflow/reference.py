"""Reference data checks: the vendor master and our own billing entities.

Arithmetic proves the *numbers* are consistent, but it can't prove the *names* are
right. Accounts-payable teams solve this with a vendor master: the supplier's TRN
identifies the vendor, and the name on the invoice must match the registered name. The
same applies to who the invoice is addressed to.
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path


def norm_name(s: str) -> str:
    s = s.casefold().replace("&", " and ")
    s = re.sub(r"\b(llc|l\.l\.c|fz-?llc|fze|co|ltd|est|trading)\b\.?", " ", s)
    return " ".join(re.sub(r"[^\w\s]", " ", s).split())


def similar(a: str, b: str) -> float:
    return SequenceMatcher(None, norm_name(a), norm_name(b)).ratio()


@dataclass(frozen=True)
class Vendor:
    trn: str
    name: str


@dataclass
class ReferenceData:
    vendors: dict[str, Vendor] = field(default_factory=dict)  # by TRN
    entities: list[str] = field(default_factory=list)  # our companies (bill-to)
    threshold: float = 0.88

    @classmethod
    def load(cls, vendors_csv: Path | None, entities: list[str] | None = None) -> ReferenceData:
        vendors = {}
        if vendors_csv and Path(vendors_csv).exists():
            with Path(vendors_csv).open(encoding="utf-8") as f:
                for row in csv.DictReader(f):
                    vendors[row["trn"].strip()] = Vendor(row["trn"].strip(), row["name"].strip())
        return cls(vendors=vendors, entities=list(entities or []))

    def vendor(self, trn: str | None) -> Vendor | None:
        return self.vendors.get(trn) if trn else None

    def name_matches(self, extracted: str | None, registered: str) -> bool:
        return bool(extracted) and similar(extracted, registered) >= self.threshold

    def entity_match(self, customer: str | None) -> str | None:
        if not customer:
            return None
        best = max(self.entities, key=lambda e: similar(customer, e), default=None)
        return best if best and similar(customer, best) >= self.threshold else None
