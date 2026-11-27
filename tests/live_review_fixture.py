"""Five local catalog fixtures with 51 independently reviewable passages."""

from datetime import UTC, date, datetime
from hashlib import sha256

from asterism.live.contracts import CapturedPage, Extraction, Scope, Verdict


class LibraryReviewFixture:
    urls = [f"https://branch-{branch}.example.org/catalog" for branch in range(1, 6)]
    goal = "Identify the collections held by each library branch."

    def capabilities(self):
        return {"anthropic": {"label": "Fixture planner", "ready": True, "discovery": True}}

    def validate(self, roles, scope):
        pass

    def search(self, provider, query, scope):
        return self.urls, {}

    def capture(self, url, scope):
        index = self.urls.index(url)
        count = 11 if index == 4 else 10
        text = "\n".join(f"Branch {index + 1} holds Collection {index * 10 + n}." for n in range(1, count + 1))
        return CapturedPage(
            url=url, title="Library catalog", text=text, published_on=date(2025, 5, 1),
            content_type="text/plain", retrieved_at=datetime.now(UTC),
            digest=sha256(text.encode()).hexdigest(),
        )

    def complete(self, provider, instruction, data, schema):
        if schema is Scope:
            return Scope(
                goal=self.goal, questions=["Which branch holds each collection?"],
                queries=["library catalog collections"], date_from=date(2025, 1, 1),
                evidence_criteria=["Check the collection name in the catalog."],
            ), {}
        if schema is Verdict:
            return Verdict(status="supported", reason="The catalog names the branch and collection."), {}
        assert schema is Extraction
        claims = []
        for line in data["source_text"].splitlines():
            branch, collection = line.removesuffix(".").split(" holds ")
            claims.append({
                "subject": {"name": branch, "kind": "organization", "context": "Library"},
                "relationship": "holds",
                "object": {"name": collection, "kind": "work", "context": "Library"},
                "statement": line, "attribution": "Library catalog", "qualifiers": [], "excerpt": line,
            })
        return Extraction(claims=claims), {}
