"""
In-memory Async MongoDB test double cho kiểm thử tích hợp Meeting Scheduler & Room.
"""
from __future__ import annotations

import copy
import datetime
import re
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional


def _norm_dt(val: Any) -> Any:
    if isinstance(val, datetime.datetime) and val.tzinfo is None:
        return val.replace(tzinfo=datetime.timezone.utc)
    return val


def _match_condition(doc: Dict[str, Any], key: str, cond: Any) -> bool:
    val = _norm_dt(doc.get(key))
    if isinstance(cond, dict):
        for op, target in cond.items():
            target = _norm_dt(target)
            if op == "$in":
                if val not in target:
                    return False
            elif op == "$ne":
                if val == target:
                    return False
            elif op == "$lt":
                if val is None or not (val < target):
                    return False
            elif op == "$lte":
                if val is None or not (val <= target):
                    return False
            elif op == "$gt":
                if val is None or not (val > target):
                    return False
            elif op == "$gte":
                if val is None or not (val >= target):
                    return False
            elif op == "$regex":
                flags = re.IGNORECASE if "i" in cond.get("$options", "") else 0
                if val is None or not re.search(target, str(val), flags):
                    return False
            elif op == "$options":
                continue
        return True
    return val == _norm_dt(cond)


def _match_query(doc: Dict[str, Any], query: Dict[str, Any]) -> bool:
    for key, val in query.items():
        if key == "$and":
            if not all(_match_query(doc, sub) for sub in val):
                return False
        elif key == "$or":
            if not any(_match_query(doc, sub) for sub in val):
                return False
        elif not _match_condition(doc, key, val):
            return False
    return True


class FakeAsyncCursor:
    def __init__(self, docs: List[Dict[str, Any]]) -> None:
        self._docs = docs
        self._iter_idx = 0

    def __aiter__(self) -> "FakeAsyncCursor":
        self._iter_idx = 0
        return self

    async def __anext__(self) -> Dict[str, Any]:
        if self._iter_idx >= len(self._docs):
            raise StopAsyncIteration
        item = copy.deepcopy(self._docs[self._iter_idx])
        self._iter_idx += 1
        return item

    def sort(self, specs: Any, direction: Optional[int] = None) -> "FakeAsyncCursor":
        spec_list = [(specs, direction or -1)] if isinstance(specs, str) else list(specs)
        for field, dir_val in reversed(spec_list):
            self._docs.sort(key=lambda d: str(d.get(field) or ""), reverse=(dir_val < 0))
        return self

    def skip(self, count: int) -> "FakeAsyncCursor":
        self._docs = self._docs[count:]
        return self

    def limit(self, count: int) -> "FakeAsyncCursor":
        self._docs = self._docs[:count]
        return self

    async def to_list(self, length: int = 100) -> List[Dict[str, Any]]:
        return [copy.deepcopy(d) for d in self._docs[:length]]


class FakeCollection:
    def __init__(self) -> None:
        self.rows: List[Dict[str, Any]] = []

    async def create_index(self, *args: Any, **kwargs: Any) -> str:
        return "ok"

    async def insert_one(self, doc: Dict[str, Any]) -> SimpleNamespace:
        stored = copy.deepcopy(doc)
        if "_id" not in stored:
            stored["_id"] = stored.get("id") or str(uuid.uuid4())
        self.rows.append(stored)
        return SimpleNamespace(inserted_id=stored["_id"])

    async def insert_many(self, docs: List[Dict[str, Any]]) -> None:
        for d in docs:
            self.rows.append(copy.deepcopy(d))

    async def find_one(self, query: Dict[str, Any], projection: Optional[Dict[str, int]] = None) -> Optional[Dict[str, Any]]:
        _ = projection
        for row in self.rows:
            if _match_query(row, query):
                return copy.deepcopy(row)
        return None

    def find(self, query: Dict[str, Any], projection: Optional[Dict[str, int]] = None) -> FakeAsyncCursor:
        _ = projection
        matched = [copy.deepcopy(r) for r in self.rows if _match_query(r, query)]
        return FakeAsyncCursor(matched)

    async def count_documents(self, query: Dict[str, Any]) -> int:
        return sum(1 for r in self.rows if _match_query(r, query))

    async def distinct(self, field: str, query: Dict[str, Any]) -> List[Any]:
        seen = []
        for r in self.rows:
            if _match_query(r, query) and r.get(field) not in seen:
                seen.append(r.get(field))
        return seen

    async def update_one(
        self, query: Dict[str, Any], update: Dict[str, Any], upsert: bool = False
    ) -> None:
        for row in self.rows:
            if _match_query(row, query):
                row.update(copy.deepcopy(update.get("$set", {})))
                return
        if upsert:
            new_doc = copy.deepcopy(query)
            new_doc.update(copy.deepcopy(update.get("$set", {})))
            await self.insert_one(new_doc)

    async def update_many(self, query: Dict[str, Any], update: Dict[str, Any]) -> None:
        for row in self.rows:
            if _match_query(row, query):
                row.update(copy.deepcopy(update.get("$set", {})))

    async def find_one_and_update(
        self,
        query: Dict[str, Any],
        update: Dict[str, Any],
        projection: Optional[Dict[str, int]] = None,
        **_kwargs: Any,
    ) -> Optional[Dict[str, Any]]:
        _ = projection
        for row in self.rows:
            if _match_query(row, query):
                row.update(copy.deepcopy(update.get("$set", {})))
                return copy.deepcopy(row)
        return None

    async def delete_many(self, query: Dict[str, Any]) -> None:
        self.rows = [r for r in self.rows if not _match_query(r, query)]


class FakeMongoDatabase:
    def __init__(self) -> None:
        self._cols: Dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        if name not in self._cols:
            self._cols[name] = FakeCollection()
        return self._cols[name]
