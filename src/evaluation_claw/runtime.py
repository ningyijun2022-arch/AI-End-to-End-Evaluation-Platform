from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
from pathlib import Path
from typing import Any, Callable, Optional, Protocol
import uuid

from .core import utc_now


@dataclass
class ToolCall:
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class ToolResult:
    name: str
    ok: bool
    output: dict[str, Any] = field(default_factory=dict)
    error: str = ""


@dataclass
class AgentMessage:
    role: str
    content: str
    created_at: str = field(default_factory=utc_now)
    tool_calls: list[ToolCall] = field(default_factory=list)
    tool_result: Optional[ToolResult] = None


@dataclass
class PlannerDecision:
    status: str
    assistant_message: str
    tool_calls: list[ToolCall] = field(default_factory=list)


@dataclass
class AgentSession:
    session_id: str
    agent_name: str
    state: dict[str, Any] = field(default_factory=dict)
    messages: list[AgentMessage] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    is_running: bool = False
    last_error: str = ""
    updated_at: str = field(default_factory=utc_now)


ToolHandler = Callable[[dict[str, Any], AgentSession], dict[str, Any]]


@dataclass
class RegisteredTool:
    name: str
    description: str
    handler: ToolHandler


class Planner(Protocol):
    def decide(self, session: AgentSession, tools: "ToolRegistry") -> PlannerDecision:
        ...


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, RegisteredTool] = {}

    def register(self, name: str, description: str, handler: ToolHandler) -> None:
        self._tools[name] = RegisteredTool(name=name, description=description, handler=handler)

    def list_tools(self) -> list[str]:
        return sorted(self._tools.keys())

    def execute(self, tool_call: ToolCall, session: AgentSession) -> ToolResult:
        tool = self._tools.get(tool_call.name)
        if tool is None:
            return ToolResult(name=tool_call.name, ok=False, error=f"Unknown tool: {tool_call.name}")
        try:
            output = tool.handler(tool_call.arguments, session)
        except Exception as exc:  # pragma: no cover - defensive path
            return ToolResult(name=tool_call.name, ok=False, error=str(exc))
        return ToolResult(name=tool_call.name, ok=True, output=output)


class FileSessionStore:
    def __init__(self, root_dir: str | Path) -> None:
        self.root_dir = Path(root_dir)
        self.root_dir.mkdir(parents=True, exist_ok=True)

    def create_session(self, agent_name: str, metadata: Optional[dict[str, Any]] = None) -> AgentSession:
        session = AgentSession(
            session_id=str(uuid.uuid4()),
            agent_name=agent_name,
            metadata=metadata or {},
        )
        self.save(session)
        return session

    def save(self, session: AgentSession) -> None:
        session.updated_at = utc_now()
        path = self.root_dir / f"{session.session_id}.json"
        payload = {
            "session_id": session.session_id,
            "agent_name": session.agent_name,
            "state": session.state,
            "messages": [self._message_to_dict(message) for message in session.messages],
            "metadata": session.metadata,
            "is_running": session.is_running,
            "last_error": session.last_error,
            "updated_at": session.updated_at,
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def load(self, session_id: str) -> AgentSession:
        path = self.root_dir / f"{session_id}.json"
        payload = json.loads(path.read_text(encoding="utf-8"))
        return AgentSession(
            session_id=payload["session_id"],
            agent_name=payload["agent_name"],
            state=payload.get("state", {}),
            messages=[self._message_from_dict(item) for item in payload.get("messages", [])],
            metadata=payload.get("metadata", {}),
            is_running=payload.get("is_running", False),
            last_error=payload.get("last_error", ""),
            updated_at=payload.get("updated_at", utc_now()),
        )

    def write_checkpoint(self, session: AgentSession, label: str) -> str:
        checkpoint_dir = self.root_dir / session.session_id
        checkpoint_dir.mkdir(parents=True, exist_ok=True)
        checkpoint_path = checkpoint_dir / f"{utc_now().replace(':', '-')}_{label}.json"
        checkpoint_path.write_text(
            json.dumps(
                {
                    "label": label,
                    "session": {
                        "session_id": session.session_id,
                        "agent_name": session.agent_name,
                        "state": session.state,
                        "metadata": session.metadata,
                        "is_running": session.is_running,
                        "last_error": session.last_error,
                        "updated_at": session.updated_at,
                    },
                    "messages": [self._message_to_dict(message) for message in session.messages],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return str(checkpoint_path)

    def _message_to_dict(self, message: AgentMessage) -> dict[str, Any]:
        payload = asdict(message)
        return payload

    def _message_from_dict(self, payload: dict[str, Any]) -> AgentMessage:
        tool_result = payload.get("tool_result")
        return AgentMessage(
            role=payload["role"],
            content=payload["content"],
            created_at=payload.get("created_at", utc_now()),
            tool_calls=[ToolCall(**item) for item in payload.get("tool_calls", [])],
            tool_result=ToolResult(**tool_result) if tool_result else None,
        )


class RuntimeEngine:
    def __init__(self, tools: ToolRegistry, store: FileSessionStore) -> None:
        self.tools = tools
        self.store = store

    def run(self, planner: Planner, session: AgentSession, max_turns: int = 20) -> AgentSession:
        session.is_running = True
        self.store.save(session)
        self.store.write_checkpoint(session, "start")

        for turn_index in range(max_turns):
            if session.metadata.get("cancel_requested"):
                session.is_running = False
                session.last_error = "Session cancelled."
                session.messages.append(
                    AgentMessage(role="system", content="Session cancelled before next planner step.")
                )
                self.store.save(session)
                self.store.write_checkpoint(session, f"cancelled_turn_{turn_index}")
                return session

            decision = planner.decide(session, self.tools)
            session.messages.append(
                AgentMessage(
                    role="assistant",
                    content=decision.assistant_message,
                    tool_calls=decision.tool_calls,
                )
            )
            self.store.save(session)

            if decision.status == "done":
                session.is_running = False
                self.store.write_checkpoint(session, f"done_turn_{turn_index}")
                self.store.save(session)
                return session
            if decision.status in {"awaiting_input", "error"}:
                session.is_running = False
                if decision.status == "error":
                    session.last_error = decision.assistant_message
                self.store.write_checkpoint(session, f"{decision.status}_turn_{turn_index}")
                self.store.save(session)
                return session

            for tool_call in decision.tool_calls:
                result = self.tools.execute(tool_call, session)
                content = (
                    f"Tool `{result.name}` executed successfully."
                    if result.ok
                    else f"Tool `{result.name}` failed: {result.error}"
                )
                session.messages.append(
                    AgentMessage(
                        role="tool",
                        content=content,
                        tool_result=result,
                    )
                )
                if not result.ok:
                    session.is_running = False
                    session.last_error = result.error
                    self.store.write_checkpoint(session, f"tool_error_{result.name}")
                    self.store.save(session)
                    return session

            self.store.write_checkpoint(session, f"turn_{turn_index}")
            self.store.save(session)

        session.is_running = False
        session.last_error = "Max turns exceeded."
        self.store.write_checkpoint(session, "max_turns_exceeded")
        self.store.save(session)
        return session
