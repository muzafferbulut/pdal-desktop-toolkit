"""Registry for discovering and retrieving registered PDAL processing tools."""

from __future__ import annotations

from typing import Dict, Type

from core.tools.base import BaseTool


class ToolRegistry:
    _tools: Dict[str, Type[BaseTool]] = {}

    @classmethod
    def register(cls, tool_cls: Type[BaseTool]) -> Type[BaseTool]:
        if not getattr(tool_cls, "name", None):
            raise ValueError(f"Tool class {tool_cls.__name__} must define a non-empty 'name'.")
        cls._tools[tool_cls.name] = tool_cls
        return tool_cls

    @classmethod
    def get_tool(cls, name: str) -> Type[BaseTool]:
        tool = cls._tools.get(name)
        if not tool:
            raise ValueError(f"Tool not found: {name}")
        return tool

    @classmethod
    def get_all_tools(cls) -> Dict[str, Type[BaseTool]]:
        return dict(cls._tools)


def register_tool(cls: Type[BaseTool]) -> Type[BaseTool]:
    return ToolRegistry.register(cls)
