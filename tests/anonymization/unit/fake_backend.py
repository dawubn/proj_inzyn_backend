"""In-memory stand-in for the backend API, used to test the benchmark without OCR or Azure.

It "masks" a document by replacing the printed values of chosen items with
mask labels, so a test knows exactly which leaks the benchmark must report.
"""

from __future__ import annotations

import itertools
import json
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import httpx

from tests.anonymization.support.catalog import CATEGORIES, PII_KINDS
from tests.anonymization.support.models import GeneratedCase, GroundTruthItem, ItemGroup

# Decides how an item appears in the output: "hide", "keep" or "partial".
Plan = Callable[[GeneratedCase, GroundTruthItem], str]


def correct_plan(case: GeneratedCase, item: GroundTruthItem) -> str:
    return "hide" if item.group == ItemGroup.PERSONAL else "keep"


def _replace(text: str, pieces: Iterable[str], label: str) -> str:
    for piece in sorted(set(pieces), key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(piece)}(?!\w)", f"[UTAJNIONO: {label}]", text)
    return text


def mask_text(case: GeneratedCase, plan: Plan) -> str:
    text = case.text

    for item in case.items:
        decision = plan(case, item)
        label = PII_KINDS[item.kind].backend_label if item.kind in PII_KINDS else "ADRES"

        if decision == "hide":
            pieces = [text for fragment in item.fragments for text in fragment.alternatives]
            text = _replace(text, pieces, label)
        elif decision == "partial":
            # Hide the critical fragments only; the rest stays readable.
            pieces = [
                text
                for fragment in item.fragments
                if fragment.critical
                for text in fragment.alternatives
            ]
            text = _replace(text, pieces, label)
        elif decision != "keep":
            raise ValueError(f"Unknown plan decision: {decision!r}.")

    return text


def handwriting_styles(case: GeneratedCase, text: str) -> list[dict[str, Any]]:
    """Azure-like styles: every handwritten value still printed in `text` is a span."""

    spans = []

    for item in case.items:
        if not item.handwritten:
            continue
        for form in item.surface_forms:
            for match in re.finditer(rf"(?<!\w){re.escape(form)}(?!\w)", text):
                spans.append({"offset": match.start(), "length": len(form)})

    if not spans:
        return []

    return [{"isHandwritten": True, "confidence": 0.9, "spans": spans}]


@dataclass
class FakeBackend:
    cases: dict[str, GeneratedCase]
    plan: Plan = correct_plan
    fail_trigger: bool = False
    # Case IDs whose analysis ends as "failed", like a cloud OCR error after retries.
    fail_analyses: set[str] = field(default_factory=set)
    ignore_categories: bool = False
    # Behaves like a backend that does not know the ai_analysis parameter.
    ai_always_runs: bool = False
    polls_before_done: int = 1
    # Behaves like an OCR result without styles (e.g. a local engine).
    report_styles: bool = True
    # Classifier confidence reported with the document type; 0.0 imitates the backend's
    # fallback to the type sent on upload, None a backend that does not report it.
    classification_confidence: float | None = 0.9
    requests: list[httpx.Request] = field(default_factory=list)
    _documents: dict[str, str] = field(default_factory=dict)
    _analyses: dict[str, dict[str, Any]] = field(default_factory=dict)
    _ids: itertools.count[int] = field(default_factory=itertools.count)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        routes: dict[tuple[str, str], Callable[[], httpx.Response]] = {
            ("GET", "/health"): lambda: httpx.Response(200, json={"status": "ok"}),
            ("POST", "/api/v1/auth/login"): lambda: httpx.Response(
                200, json={"access_token": "fake-token"}
            ),
            ("POST", "/api/v1/documents"): lambda: self._upload(request),
            ("POST", "/api/v1/redactions/legal-analysis"): lambda: self._trigger(request),
        }
        route = routes.get((request.method, path))

        if route is not None:
            return route()

        match = re.fullmatch(r"/api/v1/redactions/([^/]+)(/pages(?:/(\d+)/image)?)?", path)

        if match is None or match.group(1) not in self._analyses:
            return httpx.Response(404, json={"detail": "Not found"})

        if match.group(3):
            return httpx.Response(
                200, content=b"RIFF0000WEBP", headers={"content-type": "image/webp"}
            )

        if match.group(2):
            return httpx.Response(
                200,
                json={
                    "variants": ["original", "redacted"],
                    "pages": [{"page": 1, "width": 595.0, "height": 842.0}],
                },
            )

        return self._status(self._analyses[match.group(1)])

    def _upload(self, request: httpx.Request) -> httpx.Response:
        body = request.content.decode("latin-1")
        filename = re.search(r'filename="([^"]+)"', body)

        if filename is None or filename.group(1) not in {c.filename for c in self.cases.values()}:
            return httpx.Response(422, json={"detail": "Unknown file"})

        document_id = str(uuid.UUID(int=next(self._ids) + 1))
        self._documents[document_id] = filename.group(1)
        return httpx.Response(201, json={"id": document_id})

    def _trigger(self, request: httpx.Request) -> httpx.Response:
        if self.fail_trigger:
            return httpx.Response(500, json={"detail": "Queue unavailable"})

        params = request.url.params
        filename = self._documents[params["document_id"]]
        case = next(c for c in self.cases.values() if c.filename == filename)
        anonymize = params.get("anonymize", "true") == "true"
        categories = params.get_list("redaction_categories") or list(CATEGORIES)
        if self.ignore_categories:
            categories = list(CATEGORIES)

        analysis_id = str(uuid.UUID(int=next(self._ids) + 1))
        text = mask_text(case, self.plan) if anonymize else case.text
        ai = params.get("ai_analysis", "true") == "true" or self.ai_always_runs
        ocr: dict[str, Any] = {"content": text, "pages": []}

        if self.report_styles:
            ocr["styles"] = handwriting_styles(case, text)

        self._analyses[analysis_id] = {
            "id": analysis_id,
            "status": "queued",
            "polls": 0,
            "fails": case.case_id in self.fail_analyses,
            "error_message": None,
            "options": {
                "anonymization_enabled": anonymize,
                "redaction_categories": categories if anonymize else [],
                "ai_analysis_enabled": ai,
                "ai_model": "gpt-test" if ai else None,
            },
            "detected_document_type": case.document_type,
            "classification_confidence": self.classification_confidence,
            "ocr_raw_result": ocr,
            "legal_analysis_result": {
                "prompt": f"Dokument:\n---\n{text}\n---" if ai else "",
                "skipped": not ai,
            },
        }
        return httpx.Response(202, json={"analysis_id": analysis_id, "status": "queued"})

    def _status(self, analysis: dict[str, Any]) -> httpx.Response:
        analysis["polls"] += 1
        if analysis["polls"] > self.polls_before_done:
            if analysis["fails"]:
                analysis["status"] = "failed"
                analysis["error_message"] = "Azure OCR error: (InvalidContentLength) too large"
            else:
                analysis["status"] = "completed"
        payload = {key: value for key, value in analysis.items() if key not in {"polls", "fails"}}
        return httpx.Response(
            200, content=json.dumps(payload).encode(), headers={"content-type": "application/json"}
        )
