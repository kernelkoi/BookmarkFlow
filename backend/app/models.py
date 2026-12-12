"""Pydantic models for BookmarkFlow API (D1)."""

from typing import Optional

from pydantic import BaseModel, Field


class BookmarkIn(BaseModel):
    url: str = Field(..., description="Bookmark URL")
    title: str = ""
    folder_id: Optional[int] = None
    tags: str = ""


class BookmarkOut(BaseModel):
    id: int
    url: str
    title: str
    folder_id: Optional[int] = None
    origin: str
    tags: str
    added_at: str
    updated_at: str
    is_dead: int = 0


class FolderOut(BaseModel):
    id: int
    name: str
    parent_id: Optional[int] = None
    path: str
    origin: str
    created_at: str