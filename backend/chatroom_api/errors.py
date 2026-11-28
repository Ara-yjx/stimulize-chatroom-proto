"""Application-level error types shared across the chatroom API."""


class ChatroomNotFoundException(Exception):
    """Raised when a chatroom ID is not found in RDS."""

    def __init__(self, chatroom_id: str):
        self.chatroom_id = chatroom_id
        super().__init__(f"Chatroom not found: {chatroom_id}")


class InactiveChatroomException(Exception):
    """Raised when a chatroom exists but its status is not active."""

    def __init__(self, chatroom_id: str):
        self.chatroom_id = chatroom_id
        super().__init__(f"Chatroom is inactive: {chatroom_id}")


class LobbyAbortedException(Exception):
    """Raised when a /chat/messages call refers to a lobby that ended in 'aborted' status."""

    def __init__(self, conversation_id: str):
        self.conversation_id = conversation_id
        super().__init__(f"Lobby aborted for conversation {conversation_id}")


class InferenceError(Exception):
    """A classified provider failure without a publishable action."""

    def __init__(self, error_type: str, message: str, retryable: bool, request_id=None):
        self.error_type = error_type
        self.message = message
        self.retryable = retryable
        self.request_id = request_id
        super().__init__(f"[{error_type}] {message}")
