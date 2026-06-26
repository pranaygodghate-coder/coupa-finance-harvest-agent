"""
Executive Summary Agent Package
===============================
This package provides an ADK agent for generating executive summaries
from account materials (PPT, PDF, Excel files).

The agent analyzes documents and generates JSON content for six dashboard cards:
- Relationship Health
- Concerns
- Value Delivered
- Top Expansion Priorities
- Adoption Wins
- Benchmark & Methodology

Usage:
    from executive_summary.agent import root_agent
    
    # Run with ADK
    adk run executive_summary
"""

from .agent import root_agent

__all__ = ["root_agent"]
