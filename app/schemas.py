"""What goes IN and OUT of the API. Not the database models: we choose what is public.

TODO 1: write three Pydantic models.
  OrderOut: id (str), status (str), carrier (str | None), eta (date | None),
            delivered_on (date | None).  Add  model_config = ConfigDict(from_attributes=True)
            so it can be built straight from a database Order object.
  ChatIn:   conversation_id (str), customer_id (str), message (str, 1 to 2000 characters:
            use Field(min_length=1, max_length=2000))
  ChatOut:  answer (str)
"""

from datetime import date

from pydantic import BaseModel, ConfigDict, Field


class OrderOut(BaseModel):
    id: str
    status: str
    carrier: str | None
    eta: date | None
    delivered_on: date | None
    model_config = ConfigDict(from_attributes=True)


class ChatIn(BaseModel):
    conversation_id: str
    customer_id: str = Field(min_length=1)
    message: str = Field(min_length=1, max_length=2000)


class ChatOut(BaseModel):
    answer: str


class DocumentIn(BaseModel):
    filename: str = Field(pattern=r"^[a-z0-9_-]+\.md$", max_length=100)
    content: str = Field(min_length=1, max_length=100_000)
