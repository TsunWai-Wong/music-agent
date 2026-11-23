"""The tool that asks the appreciation sub-agent to research a work."""

from collections.abc import Callable
from typing import Literal

from agent.event_store import RunState
from agent.subagents import Mode, SubAgentRegistry, SubTask


def build_appreciation_subagent_tools(
    subagents: SubAgentRegistry, agent_name: str
) -> list[Callable[..., str]]:
    """Build the tool that starts the appreciation sub-agent.

    Args:
        subagents: The registry that holds the sub-agent.
        agent_name: The sub-agent's registered name.

    Returns:
        The tools.
    """

    def delegate_agent_appreciation(
        title: str,
        artist: str,
        kind: Literal["song", "album"],
        question: str,
        thoroughness: Literal["quick", "medium", "deep"],
        listener: str = "",
        state: RunState | None = None,
    ) -> str:
        """Research one song or album to help the user enjoy it.
        Runs a sub-agent that sees none of this chat, so fill every field.
        It waits for the sub-agent's report and is slower than other tools.
        Use it for a work's meaning, story, sound or how to listen, not for
        a single fact.

        Args:
            title: The work's title, as the artist writes it.
            artist: The main artist.
            kind: song or album.
            question: What the user wants to know, in one sentence.
            thoroughness: quick for one narrow question, medium for how to
                listen or a full guide, deep to also read fan discussions.
            listener: What the user knows and likes, and their language.
            state: The parent's run. Filled in by the registry.

        Returns:
            The sub-agent's report, or text starting with "Error:".
        """
        if state is None:
            raise ValueError("delegate_agent_appreciation needs the parent's run")
        brief = SubTask(
            task=(
                f'Help a listener appreciate the {kind} "{title}" by {artist}.\n'
                f"Thoroughness: {thoroughness}"
            ),
            context=listener,
            inputs={"question": question},
        )
        result = subagents.start_agent(
            agent_name, brief, state, mode=Mode.BLOCKING
        ).get_result()
        return result.text if result.ok else f"Error: {result.error}"

    return [delegate_agent_appreciation]
