"""Customer/prospect discovery is owned by Dwight (research), not a new role."""

import unittest

from agency.agents import ceo, planner, research
from agency.contracts import AgentName, ExecutionPlan, PlanStep
from agency.orchestration import _enforce_specialist_routes


class CustomerDiscoveryRoutingTests(unittest.TestCase):
    def test_dwight_instructions_cover_customer_discovery_without_invented_contacts(self) -> None:
        instructions = research.get_agent().instructions
        self.assertEqual(research.get_agent().name, AgentName.RESEARCH)
        for phrase in (
            "customer discovery",
            "prospects",
            "market segments",
            "Ground every claim in sources actually returned",
            "never invent contact",
        ):
            self.assertIn(phrase, instructions)
        self.assertIn("customer", planner.get_agent().instructions.lower())
        self.assertIn("research (Dwight)", ceo.get_agent().instructions)

    def test_planner_role_mismatches_for_discovery_are_routed_to_research(self) -> None:
        plan = ExecutionPlan(steps=[
            PlanStep(
                step_id="discovery",
                description="Identify potential customers and their contact channels",
                agent=AgentName.CONTENT,
            ),
            PlanStep(
                step_id="leads",
                description="Find qualified prospects in the mid-market segment",
                agent=AgentName.DATA,
            ),
            PlanStep(
                step_id="outreach",
                description="Write personalized outreach emails to prospects",
                agent=AgentName.RESEARCH,
            ),
            PlanStep(
                step_id="draft",
                description="Draft customer discovery interview guide",
                agent=AgentName.RESEARCH,
            ),
        ])
        corrected, changes = _enforce_specialist_routes(plan)
        self.assertEqual(
            [step.agent for step in corrected.steps],
            [
                AgentName.RESEARCH,
                AgentName.RESEARCH,
                AgentName.CONTENT,
                AgentName.CONTENT,
            ],
        )
        self.assertEqual(
            [(change["step_id"], change["to_agent"]) for change in changes],
            [
                ("discovery", "research"),
                ("leads", "research"),
                ("outreach", "content"),
                ("draft", "content"),
            ],
        )


if __name__ == "__main__":
    unittest.main()
