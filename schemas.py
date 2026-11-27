from pydantic import BaseModel

class  AskRequest(BaseModel):

    session_id: str
    question: str

class LoginRequest(BaseModel):
    password: str

class KeyIn(BaseModel):
    pw: str