"""Small executable model for a proposal and its acceptance. No persistence or IAM."""
from dataclasses import dataclass, replace
from datetime import date
from typing import Optional


@dataclass(frozen=True)
class Mandate:
    mandate_id: str
    object_id: str
    right: str
    grantor: str
    partner: str
    territories: tuple[str, ...]
    starts_on: date
    ends_on: date
    accepted_on: Optional[date] = None

    def covers(self, object_id: str, right: str, territory: str, on: date) -> bool:
        return (
            self.accepted_on is not None
            and self.accepted_on <= on
            and self.starts_on <= on <= self.ends_on
            and self.object_id == object_id
            and self.right == right
            and territory in self.territories
        )


def project(events: list[dict], known_objects: dict[str, str]) -> dict[str, Mandate]:
    """Replay an ordered demo ledger. Repeated deliveries are idempotent."""
    mandates = {}
    seen = {}
    kind_for_right = {"publishing_admin": "work", "master_license": "recording"}
    for event in events:
        event_id = event["event_id"]
        if event_id in seen:
            if event != seen[event_id]:
                raise ValueError(f"Different content for event {event_id}")
            continue
        seen[event_id] = event
        key = event["mandate_id"]
        if event["type"] == "proposed":
            if key in mandates:
                raise ValueError(f"Mandate {key} already exists")
            right = event["right"]
            if right not in kind_for_right or known_objects.get(event["object_id"]) != kind_for_right[right]:
                raise ValueError("Right and object type do not match")
            terms = Mandate(key, event["object_id"], right, event["actor"], event["partner"],
                            tuple(event["territories"]), date.fromisoformat(event["starts_on"]),
                            date.fromisoformat(event["ends_on"]))
            if not terms.territories or terms.starts_on > terms.ends_on:
                raise ValueError("Invalid territory or period")
            mandates[key] = terms
        elif event["type"] == "accepted":
            terms = mandates.get(key)
            if terms is None or terms.partner != event["actor"] or terms.accepted_on is not None:
                raise ValueError("Acceptance requires the pending proposal and its named partner")
            mandates[key] = replace(terms, accepted_on=date.fromisoformat(event["on"]))
        else:
            raise ValueError("Unsupported event type")
    return mandates
