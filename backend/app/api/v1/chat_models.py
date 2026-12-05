"""Request models shared by Alpha chat backends."""

from typing import Literal

from pydantic import Field
from pydantic.json_schema import SkipJsonSchema

from app.api.v1.auth import Input, TextValue

type ChatStatus = Literal["active", "archived"]


class ChatCreate(Input):
    title: TextValue | SkipJsonSchema[None] = Field(None, min_length=1, max_length=120)


class ChatPatch(ChatCreate):
    version: int = Field(ge=1, strict=True)
    status: ChatStatus | SkipJsonSchema[None] = None
