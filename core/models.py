"""
core/models.py
--------------
Pydantic v2 contract layer — Strict Constraint Engine for Sanaa Nexus.
All creative pipeline data must be validated through these models before
any agent processes or persists it.
"""

from __future__ import annotations

from typing import List, Literal, Optional

from pydantic import BaseModel, model_validator


class AssetRequirement(BaseModel):
    """
    Represents a single production asset required by a narrative node.

    Fields
    ------
    asset_type      : One of the four canonical asset categories.
    description     : Human-readable specification of the asset.
    temporal_marker : Optional timecode or scene marker (e.g. '0:05-0:10').
    """

    asset_type: Literal["audio_cue", "visual_render", "ui_element", "script_block"]
    description: str
    temporal_marker: Optional[str] = None


class NarrativeNode(BaseModel):
    """
    An atomic narrative unit within a creative campaign blueprint.

    Fields
    ------
    node_id : Unique identifier for this node within its blueprint.
    theme   : The overarching creative or emotional theme.
    content : The narrative body — copy, direction, or scene description.
    assets  : Ordered list of production assets required to realise this node.
    """

    node_id: str
    theme: str
    content: str
    assets: List[AssetRequirement]


class CreativeBlueprint(BaseModel):
    """
    Top-level creative campaign document.
    Validated on construction — duplicate node_id values cause immediate failure.

    Fields
    ------
    project_title    : Campaign or project name.
    target_audience  : Primary demographic descriptor.
    narrative_nodes  : Ordered sequence of NarrativeNode objects.
    """

    project_title: str
    target_audience: str
    narrative_nodes: List[NarrativeNode]

    @model_validator(mode="after")
    def validate_flow(self) -> "CreativeBlueprint":
        """
        Enforce structural integrity: no two narrative nodes may share the same
        node_id.  Duplicate node identifiers indicate a malformed agent output
        or a hallucinated LLM response.

        Raises
        ------
        ValueError
            If one or more duplicate node_id values are detected.
        """
        seen: set[str] = set()
        duplicates: list[str] = []

        for node in self.narrative_nodes:
            if node.node_id in seen:
                duplicates.append(node.node_id)
            else:
                seen.add(node.node_id)

        if duplicates:
            raise ValueError(
                f"CreativeBlueprint validation failed: duplicate node_id values "
                f"detected — {duplicates}. Each narrative node must have a unique "
                f"identifier. This is likely a hallucinated or malformed LLM response."
            )

        return self
