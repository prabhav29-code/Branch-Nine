"""CEO-led orchestration with dependency-aware concurrent specialist execution."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from uuid import UUID

from pydantic import ValidationError

from agency.agents.base import run_agent
from agency.agents.builder import get_agent as get_builder
from agency.agents.ceo import get_agent as get_ceo
from agency.agents.content import get_agent as get_content
from agency.agents.data import get_agent as get_data
from agency.agents.planner import get_agent as get_planner
from agency.agents.qa import get_agent as get_qa
from agency.agents.research import get_agent as get_research
from agency.contracts import (
    AgentName,
    AgentResult,
    AgentTask,
    ExecutionPlan,
    OrchestrationResult,
    PlanStep,
    QAReview,
    SPECIALIST_AGENTS,
    Task,
    MemoryType,
    TaskStatus,
)
from agency.state import AgencyState
from agency.providers import OpenRouterExecutionError
from agency.memory import ContextBuilder, WorkflowMemory, default_memory
from agency.config import RetryPolicy, load_retry_policy
from agency.monitoring import build_monitor_report

AgentExecutor = Callable[[AgentName, AgentTask], Awaitable[AgentResult]]
logger = logging.getLogger(__name__)

_SIMPLE_CONVERSATION = re.compile(
    r"^(?:hi|hello|hey|good morning|good afternoon|good evening|"
    r"how are you(?: doing)?|what can you do|who are you|"
    r"thanks|thank you)(?: michael)?[.!?\s]*$",
    re.IGNORECASE,
)


def _is_simple_conversation(message: str) -> bool:
    """Small guard against a malformed CEO classification swallowing objectives."""
    return bool(_SIMPLE_CONVERSATION.fullmatch(message.strip()))


_INTERNAL_REPLY = re.compile(
    r"\b(this is (a |an )?(simple greeting|greeting)|no planning|"
    r"workflow is needed|i('ll| will) respond|the user (said|asked))\b",
    re.IGNORECASE,
)


def _is_internal_classification(summary: str) -> bool:
    return bool(_INTERNAL_REPLY.search(summary))


def _simple_conversation_reply(message: str) -> str:
    normalized = message.strip().lower().rstrip(".!? ")
    if normalized.startswith("thank"):
        return "You're welcome! What would you like to work on next?"
    if normalized.startswith("how are you"):
        return "I'm ready to help. What would you like us to work on?"
    if normalized.startswith("what can you do"):
        return (
            "I can plan work, coordinate research and analysis, draft content, "
            "and review the results. What would you like me to take on?"
        )
    if normalized.startswith("who are you"):
        return "I'm Michael, your agency's CEO and coordinator. What can I help with?"
    return "Hi! I'm Michael. What would you like us to work on?"


class OrchestrationError(RuntimeError):
    """A controlled workflow failure already recorded in AgencyState."""


def _direct_specialist(value: object) -> AgentName | None:
    """Accept only canonical specialist IDs returned by CEO intake."""
    if isinstance(value, AgentName) and value in SPECIALIST_AGENTS:
        return value
    if isinstance(value, str):
        try:
            agent = AgentName(value.strip().lower())
        except ValueError:
            return None
        return agent if agent in SPECIALIST_AGENTS else None
    return None


def _enforce_specialist_routes(
    plan: ExecutionPlan,
) -> tuple[ExecutionPlan, list[dict[str, str]]]:
    """Correct clear step/role mismatches against the existing specialist remits."""
    corrected: list[PlanStep] = []
    corrections: list[dict[str, str]] = []
    for step in plan.steps:
        description = step.description.lower()
        expected: AgentName | None = None
        if re.search(r"\b(code|coding|implement|debug|refactor|software|script)\b", description):
            expected = AgentName.BUILDER
        elif re.search(
            r"^\s*(draft|write|compose|email|copyedit|proofread|rewrite)\b",
            description,
        ) or re.search(r"\b(article|copy|campaign|blog|newsletter|outreach email)\b", description):
            expected = AgentName.CONTENT
        elif re.search(
            r"\b(research|find|identify|source|verify|evidence|investigate|prospect|"
            r"prospects|prospecting|customer|customers|discovery|lead|leads|market)\b",
            description,
        ):
            # Customer/prospect discovery belongs to research (Dwight).
            expected = AgentName.RESEARCH
        elif re.search(r"\b(draft|write|email|compose)\b", description):
            expected = AgentName.CONTENT
        elif re.search(r"\b(analy[sz]e|analysis|rank|compare|rubric|calculate|score|quantitative)\b", description):
            expected = AgentName.DATA
        if expected is not None and expected != step.agent:
            corrections.append({
                "step_id": step.step_id,
                "description": step.description,
                "from_agent": step.agent.value,
                "to_agent": expected.value,
            })
            step = step.model_copy(update={"agent": expected})
        corrected.append(step)
    return ExecutionPlan(steps=corrected), corrections


def _apply_plan_corrections(
    result: AgentResult, plan: ExecutionPlan, corrections: list[dict[str, str]],
) -> AgentResult:
    if not corrections:
        return result
    return result.model_copy(update={
        "output": {
            **result.output,
            "plan": plan.model_dump(mode="json"),
            "routing_corrections": corrections,
        }
    })


def openrouter_executor(agent: AgentName, task: AgentTask) -> Awaitable[AgentResult]:
    factories = {
        AgentName.CEO: get_ceo,
        AgentName.PLANNER: get_planner,
        AgentName.RESEARCH: get_research,
        AgentName.BUILDER: get_builder,
        AgentName.DATA: get_data,
        AgentName.CONTENT: get_content,
        AgentName.QA: get_qa,
    }
    try:
        factory = factories[agent]
    except KeyError as exc:
        raise ValueError(f"Agent is not executable in this workflow: {agent.value}") from exc
    return run_agent(factory(), task)


class OrchestrationService:
    """Coordinates planning, specialist work, QA, and CEO synthesis.

    The executor is injectable, allowing deterministic tests and later execution
    adapters without coupling orchestration to the HTTP API or a worker runtime.
    Automatic provider retries follow the configured bounded retry policy.
    """

    def __init__(
        self, state: AgencyState, executor: AgentExecutor = openrouter_executor,
        memory: WorkflowMemory | None = None,
        retry_policy: RetryPolicy | None = None,
    ):
        self.state = state
        self.executor = executor
        self.memory = memory or default_memory
        self.context_builder = ContextBuilder(self.memory)
        self.retry_policy = retry_policy or load_retry_policy()
        self._agent_execution_locks = {agent: asyncio.Lock() for agent in AgentName}

    async def run(self, task_id: UUID) -> OrchestrationResult:
        root = await self.state.get_task(task_id)
        if root is None:
            raise OrchestrationError(f"Unknown task: {task_id}")
        try:
            logger.info("Workflow task started", extra={"task_id": str(task_id)})
            await self.state.assign_task(task_id, AgentName.CEO)
            await self.state.start_task(task_id)
            await self._remember(
                task_id, task_id, None, MemoryType.USER_REQUEST,
                {"description": root.description, "task_type": root.task_type},
                relevant_agents=list(AgentName), importance=5,
            )
            initial = await self._call(
                AgentName.CEO, root, "Decide whether this request needs planning.",
                {"phase": "intake", "request": root.description},
            )
            if (_is_simple_conversation(root.description)
                    and _is_internal_classification(initial.summary)):
                initial = initial.model_copy(update={
                    "summary": _simple_conversation_reply(root.description),
                    "output": {
                        **initial.output,
                        "conversation_response_source": "deterministic_safety_fallback",
                    },
                })
            await self.state.add_agent_result(task_id, initial)
            await self._remember(
                task_id, task_id, AgentName.CEO, MemoryType.CEO_DECISION,
                {"summary": initial.summary, "output": initial.output},
                relevant_agents=[AgentName.PLANNER, AgentName.CEO],
            )

            planner_result: AgentResult | None = None
            requires_planning = initial.output.get("requires_planning", True)
            direct_agent = _direct_specialist(initial.output.get("direct_agent"))
            if _is_simple_conversation(root.description):
                # Greetings and ordinary conversation are answered by Michael
                # directly. Do not create planner/specialist/QA work for them.
                await self.state.complete_task(task_id, initial)
                await self._remember(
                    task_id, task_id, AgentName.CEO, MemoryType.FINAL_RESULT,
                    {"summary": initial.summary, "output": initial.output},
                    relevant_agents=[AgentName.CEO], importance=5,
                )
                return OrchestrationResult(
                    task_id=task_id, summary=initial.summary,
                    specialist_results=[], qa_review=None, final_result=initial,
                )
            if requires_planning or direct_agent is None:
                if not requires_planning and direct_agent is None:
                    # A missing route on an objective is not conversational intent.
                    logger.warning(
                        "CEO returned no specialist route for an objective; delegating to Planner",
                        extra={"task_id": str(task_id), "fallback": AgentName.PLANNER.value},
                    )
                plan, planner_result, planner_task = await self._make_plan(root, task_id)
                plan, corrections = _enforce_specialist_routes(plan)
                planner_result = _apply_plan_corrections(planner_result, plan, corrections)
                if corrections:
                    logger.warning("Planner specialist routes corrected", extra={
                        "task_id": str(task_id), "corrections": corrections,
                    })
                await self.state.add_agent_result(task_id, planner_result)
                await self._remember(
                    task_id, planner_task.task_id, AgentName.PLANNER, MemoryType.PLAN,
                    {"plan": plan.model_dump(mode="json"), "summary": planner_result.summary},
                    relevant_agents=[AgentName.CEO, AgentName.QA, *SPECIALIST_AGENTS],
                    importance=5,
                )
                routing = await self._call(
                    AgentName.CEO, root, "Review the Planner's execution plan and confirm or adjust routing.",
                    {"phase": "route_review"},
                )
                await self.state.add_agent_result(task_id, routing)
                await self._remember(
                    task_id, task_id, AgentName.CEO, MemoryType.CEO_DECISION,
                    {"summary": routing.summary, "output": routing.output},
                    relevant_agents=[AgentName.CEO, AgentName.QA, *SPECIALIST_AGENTS],
                )
                if "plan" in routing.output:
                    plan = ExecutionPlan.model_validate(routing.output["plan"])
                plan, corrections = _enforce_specialist_routes(plan)
                if corrections:
                    planner_result = _apply_plan_corrections(planner_result, plan, corrections)
                    await self.state.add_agent_result(task_id, planner_result)
                    await self._remember(
                        task_id, planner_task.task_id, AgentName.PLANNER, MemoryType.PLAN,
                        {"plan": plan.model_dump(mode="json"),
                         "routing_corrections": corrections},
                        relevant_agents=[AgentName.CEO, AgentName.QA, *SPECIALIST_AGENTS],
                        importance=5,
                    )
                    logger.warning("CEO-reviewed plan routes corrected", extra={
                        "task_id": str(task_id), "corrections": corrections,
                    })
            else:
                plan = ExecutionPlan(steps=[PlanStep(
                    step_id="direct-1", description=root.description, agent=direct_agent
                )])

            ordered = self._dependency_order(plan)
            child_ids = await self._create_plan_tasks(root, ordered)
            attempts_by_step: dict[str, int] = {}
            completed = await self._run_specialist_graph(
                root, ordered, child_ids, attempts_by_step
            )
            review, qa_result, qa_task = await self._review(root, task_id)
            await self.state.add_agent_result(task_id, qa_result)
            await self._record_qa_review(
                review, {step.step_id: child_ids[step.step_id] for step in ordered}
            )
            logger.info(
                "QA passed" if review.passed else "QA rejected work",
                extra={"task_id": str(task_id), "score": review.score,
                       "rejected_steps": review.retry_step_ids},
            )
            await self._remember(
                task_id, qa_task.task_id, AgentName.QA, MemoryType.QA_FINDING,
                {"review": review.model_dump(mode="json"), "summary": qa_result.summary},
                relevant_agents=[AgentName.CEO, *[
                    step.agent for step in ordered if step.step_id in review.retry_step_ids
                ]], importance=5,
            )

            # QA feedback is retained; the CEO may authorize bounded rework.
            if not review.passed:
                if review.recommended_action != "retry" or not review.retry_step_ids:
                    raise OrchestrationError(
                        "QA rejected the specialist results: "
                        + "; ".join(review.issues + review.missing_requirements)
                    )
                decision = await self._call(
                    AgentName.CEO, root, "Decide whether to retry QA findings.",
                    {"phase": "qa_decision"},
                )
                requested = decision.output.get("retry_step_ids", [])
                approved = [
                    sid for sid in requested
                    if sid in review.retry_step_ids
                    and attempts_by_step.get(sid, 0) < self.retry_policy.max_attempts_per_task
                ]
                if not approved:
                    raise OrchestrationError(
                        "QA rejected the work and no retry was approved or available"
                    )
                retry_task_ids: dict[str, UUID] = {}
                for step in ordered:
                    if step.step_id not in approved:
                        continue
                    logger.info("QA retry scheduled", extra={
                        "task_id": str(task_id), "step_id": step.step_id,
                        "agent": step.agent.value,
                        "attempt": attempts_by_step.get(step.step_id, 0) + 1,
                    })
                    await self.state.mark_retrying(
                        child_ids[step.step_id], step.agent,
                        attempts_by_step.get(step.step_id, 0) + 1,
                    )
                    retry_task = await self._create_retry_task(root, step, child_ids)
                    retry_task_ids[step.step_id] = retry_task.task_id
                    retry_result = await self._run_specialist(
                        retry_task, step,
                        {"phase": "qa_retry", "step_id": step.step_id},
                        workflow_id=task_id, attempts=attempts_by_step,
                    )
                    completed[step.step_id] = retry_result
                    await self.state.add_agent_result(task_id, retry_result)
                    await self._remember(
                        task_id, retry_task.task_id, step.agent, MemoryType.SPECIALIST_OUTPUT,
                        {"step_id": step.step_id, "summary": retry_result.summary,
                         "output": retry_result.output},
                        relevant_agents=[AgentName.CEO, AgentName.QA], importance=5,
                    )
                if approved:
                    review, qa_result, qa_task = await self._review(root, task_id)
                    await self.state.add_agent_result(task_id, qa_result)
                    await self._record_qa_review(
                        review, retry_task_ids
                    )
                    logger.info(
                        "QA passed after retry" if review.passed else "QA rejected retried work",
                        extra={"task_id": str(task_id), "score": review.score,
                               "rejected_steps": review.retry_step_ids},
                    )
                    await self._remember(
                        task_id, qa_task.task_id, AgentName.QA, MemoryType.QA_FINDING,
                        {"review": review.model_dump(mode="json"), "summary": qa_result.summary},
                        relevant_agents=[AgentName.CEO], importance=5,
                    )
                if not review.passed:
                    raise OrchestrationError(
                        "QA rejected the retried work: "
                        + "; ".join(review.issues + review.missing_requirements)
                    )

            await self._run_monitor(root, task_id)

            final = await self._call(
                AgentName.CEO, root, "Synthesize the verified work into the final response.",
                {
                    "phase": "final",
                },
            )
            await self.state.complete_task(task_id, final)
            await self._remember(
                task_id, task_id, AgentName.CEO, MemoryType.FINAL_RESULT,
                {"summary": final.summary, "output": final.output},
                relevant_agents=[AgentName.CEO], importance=5,
            )
            # Nothing reaches a customer until a human approves this completed
            # draft. Greeting-only conversations returned earlier above.
            await self.state.request_delivery_approval(task_id)
            logger.info("Workflow task completed", extra={"task_id": str(task_id)})
            return OrchestrationResult(
                task_id=task_id,
                summary=final.summary,
                specialist_results=list(completed.values()),
                qa_review=review,
                final_result=final,
            )
        except asyncio.CancelledError:
            logger.warning("Workflow execution cancelled", extra={"task_id": str(task_id)})
            await asyncio.shield(self._cancel_active_workflow(root.workflow_id or root.task_id))
            raise
        except Exception as exc:
            message = str(exc) or type(exc).__name__
            ceo_execution_failed = (
                isinstance(exc, OpenRouterExecutionError)
                and exc.metadata.agent == AgentName.CEO
                and exc.metadata.task_id == task_id
            )
            try:
                await self.state.fail_task(
                    task_id, message, mark_agent_failed=ceo_execution_failed
                )
            except (KeyError, ValueError):
                pass
            await self._remember(
                task_id, task_id, None, MemoryType.TASK_RESULT,
                {"status": "failed", "error": message},
                relevant_agents=[AgentName.CEO], importance=5,
            )
            logger.error("Workflow task failed", extra={"task_id": str(task_id),
                                                          "error_type": type(exc).__name__})
            raise OrchestrationError(message) from exc

    async def _cancel_active_workflow(self, workflow_id: UUID) -> None:
        """Persist cancellation for every active workflow task and release its agents."""
        tasks = [
            task for task in await self.state.list_tasks()
            if task.workflow_id == workflow_id and task.status not in {
                TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED,
                TaskStatus.BLOCKED,
            }
        ]
        # Cancel child assignments first; cancelling the root then closes the workflow.
        tasks.sort(key=lambda task: task.parent_task_id is None)
        for task in tasks:
            try:
                await self.state.cancel_task(task.task_id)
            except (KeyError, ValueError):
                continue

    async def _run_specialist_graph(
        self, root: Task, ordered: list[PlanStep], child_ids: dict[str, UUID],
        attempts: dict[str, int],
    ) -> dict[str, AgentResult]:
        """Run ready independent tasks concurrently, then expose results to dependents."""
        by_id = {step.step_id: step for step in ordered}
        pending = set(by_id)
        completed: dict[str, AgentResult] = {}
        failures: list[tuple[PlanStep, Exception]] = []
        blocked: set[str] = set()
        while pending:
            for step_id in tuple(pending):
                step = by_id[step_id]
                if any(dependency in blocked for dependency in step.depends_on):
                    task = await self.state.get_task(child_ids[step_id])
                    if task is not None and task.status in {
                        TaskStatus.PENDING, TaskStatus.ASSIGNED,
                    }:
                        reason = "Blocked because a required dependency failed"
                        await self.state.block_task(task.task_id, reason)
                        await self._remember(
                            root.workflow_id or root.task_id, task.task_id, step.agent,
                            MemoryType.TASK_RESULT, {"status": "blocked", "error": reason},
                            relevant_agents=[AgentName.CEO], importance=5,
                        )
                    pending.remove(step_id)
                    blocked.add(step_id)

            ready = [step for step in ordered if step.step_id in pending and all(
                dependency in completed for dependency in step.depends_on
            )]
            # One in-flight task per named agent because AgentState represents
            # one current assignment per role. Different roles still run together.
            batch: list[PlanStep] = []
            selected_agents: set[AgentName] = set()
            for step in ready:
                if step.agent in selected_agents:
                    continue
                selected_agents.add(step.agent)
                batch.append(step)
            if not batch:
                if pending:
                    raise OrchestrationError("No runnable tasks remain; dependency graph is blocked")
                break

            for step in ordered:
                if step.step_id not in pending or step in batch or not step.depends_on:
                    continue
                waiting_task = await self.state.get_task(child_ids[step.step_id])
                if waiting_task is not None:
                    await self.state.mark_waiting(
                        waiting_task.task_id, step.agent,
                        "Waiting for dependencies: " + ", ".join(step.depends_on),
                    )

            outcomes = await asyncio.gather(*(
                self._run_step(root, step, child_ids[step.step_id], attempts)
                for step in batch
            ), return_exceptions=True)
            for step, outcome in zip(batch, outcomes):
                pending.remove(step.step_id)
                if isinstance(outcome, BaseException):
                    failures.append((step, outcome))
                    blocked.add(step.step_id)
                    await self._block_dependents(
                        step, ordered, child_ids, root.workflow_id or root.task_id, str(outcome)
                    )
                    # Mark dependent plan nodes as blocked in this scheduler pass.
                    blocked.update(self._descendants(step.step_id, ordered))
                    continue
                task, result = outcome
                completed[step.step_id] = result
                await self.state.add_agent_result(root.task_id, result)
                downstream_agents = [
                    future.agent for future in ordered if step.step_id in future.depends_on
                ]
                await self._remember(
                    root.workflow_id or root.task_id, task.task_id, step.agent,
                    MemoryType.SPECIALIST_OUTPUT,
                    {"step_id": step.step_id, "summary": result.summary,
                     "output": result.output,
                     "execution": result.execution.model_dump(mode="json")
                     if result.execution else None},
                    relevant_agents=[AgentName.CEO, AgentName.QA, *downstream_agents],
                    importance=5,
                )
            done_count = len(completed) + len(blocked)
            await self.state.update_progress(
                root.task_id, min(85, 20 + done_count * 60 // max(1, len(ordered))),
                f"Completed {len(completed)} of {len(ordered)} specialist steps",
            )
        if failures:
            failed_step, error = failures[0]
            raise OrchestrationError(f"{failed_step.step_id} failed: {error}") from error
        if blocked:
            raise OrchestrationError("One or more specialist tasks were blocked")
        return completed

    async def _run_step(
        self, root: Task, step: PlanStep, task_id: UUID, attempts: dict[str, int]
    ) -> tuple[Task, AgentResult]:
        task = await self.state.get_task(task_id)
        if task is None:
            raise OrchestrationError(f"Unknown planned task: {task_id}")
        result = await self._run_specialist(
            task, step, {"phase": "specialist", "step_id": step.step_id},
            workflow_id=root.workflow_id or root.task_id, attempts=attempts,
        )
        completed_task = await self.state.get_task(task_id)
        # A retry may complete a replacement child task; use the result task ID
        # from execution metadata when available for persistence/context linkage.
        result_task_id = result.execution.task_id if result.execution and result.execution.task_id else task_id
        if result_task_id != task_id:
            await self.state.resolve_task_retry(task_id, result)
            completed_task = await self.state.get_task(task_id)
        return completed_task or task, result

    @staticmethod
    def _descendants(step_id: str, ordered: list[PlanStep]) -> set[str]:
        blocked = {step_id}
        changed = True
        while changed:
            changed = False
            for step in ordered:
                if step.step_id not in blocked and any(dep in blocked for dep in step.depends_on):
                    blocked.add(step.step_id)
                    changed = True
        return blocked - {step_id}

    async def _make_plan(
        self, root: Task, parent_id: UUID
    ) -> tuple[ExecutionPlan, AgentResult, Task]:
        planner_task = await self.state.create_child_task(
            parent_id, root.description, "planning", root.priority, []
        )
        await self.state.assign_task(planner_task.task_id, AgentName.PLANNER)
        await self.state.start_task(planner_task.task_id)
        await self.state.start_agent_work(planner_task.task_id, AgentName.PLANNER, "Creating execution plan")
        feedback: str | None = None
        for attempt in range(1, self.retry_policy.max_attempts_per_task + 1):
            if attempt > 1:
                await self.state.mark_retrying(planner_task.task_id, AgentName.PLANNER, attempt)
                await self.state.start_task(planner_task.task_id, AgentName.PLANNER)
                await self.state.start_agent_work(
                    planner_task.task_id, AgentName.PLANNER, "Correcting the execution plan"
                )
            try:
                result = await self._call(
                    AgentName.PLANNER, planner_task,
                    "Create an executable specialist plan. " + (
                        "Correct the prior plan using this validation feedback: " + feedback
                        if feedback else ""
                    ),
                    {"phase": "planner", "validation_feedback": feedback},
                    workflow_id=parent_id, attempt=attempt,
                )
                plan = ExecutionPlan.model_validate(result.output.get("plan", result.output))
                await self.state.complete_task(planner_task.task_id, result)
                return plan, result, planner_task
            except ValidationError as exc:
                errors = [
                    f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
                    for item in exc.errors(include_input=False)[:8]
                ]
                feedback = (
                    "The plan must contain only executable specialist agents with exact IDs: "
                    "research, builder, data, or content. Planner, CEO, QA, monitor, and voice "
                    "are not valid plan-step agents. Validation issues: " + "; ".join(errors)
                )
                if attempt >= self.retry_policy.max_attempts_per_task:
                    await self.state.fail_task(planner_task.task_id, feedback)
                    raise OrchestrationError(feedback) from exc
                logger.warning("Planner output failed validation; requesting bounded correction", extra={
                    "task_id": str(planner_task.task_id), "attempt": attempt,
                    "next_attempt": attempt + 1,
                })
            except Exception as exc:
                await self.state.fail_task(planner_task.task_id, str(exc) or type(exc).__name__)
                raise
        raise OrchestrationError("Planner exhausted the configured plan correction limit")

    async def _create_plan_tasks(self, root: Task, steps: list[PlanStep]) -> dict[str, UUID]:
        ids: dict[str, UUID] = {}
        for position, step in enumerate(steps, start=1):
            unknown = set(step.depends_on) - ids.keys()
            if unknown:
                raise ValueError(f"Dependencies must precede dependent steps: {sorted(unknown)}")
            child = await self.state.create_child_task(
                root.task_id, step.description, step.agent.value, root.priority,
                [ids[dep] for dep in step.depends_on],
                max_attempts=self.retry_policy.max_attempts_per_task,
                workflow_position=step.step_id,
                workflow_step_index=position,
                workflow_step_count=len(steps),
            )
            ids[step.step_id] = child.task_id
        return ids

    async def _run_specialist(
        self, task: Task, step: PlanStep, context: dict[str, object],
        *, workflow_id: UUID, attempts: dict[str, int],
    ) -> AgentResult:
        first_attempt = attempts.get(step.step_id, 0) + 1
        while True:
            attempt = attempts.get(step.step_id, 0) + 1
            if attempt > self.retry_policy.max_attempts_per_task:
                raise OrchestrationError(
                    f"{step.step_id} exhausted the configured retry limit"
                )
            current = task
            try:
                if attempt == first_attempt:
                    await self.state.assign_task(current.task_id, step.agent)
                    await self.state.start_task(current.task_id)
                else:
                    await self.state.start_task(current.task_id, step.agent)
                await self.state.start_agent_work(current.task_id, step.agent, step.description)
                attempts[step.step_id] = attempt
                logger.info("Agent attempt started", extra={
                    "task_id": str(current.task_id), "workflow_id": str(workflow_id),
                    "agent": step.agent.value, "attempt": attempt,
                })
                result = await self._call(
                    step.agent, current, step.description, context,
                    workflow_id=workflow_id, attempt=attempt, allow_provider_retry=False,
                )
                await self.state.complete_task(current.task_id, result)
                logger.info("Agent attempt succeeded", extra={
                    "task_id": str(current.task_id), "agent": step.agent.value,
                    "attempt": attempt,
                })
                return result
            except Exception as exc:
                error = str(exc) or type(exc).__name__
                retryable = (
                    exc.metadata.retryable if isinstance(exc, OpenRouterExecutionError) else False
                )
                if self.retry_policy.may_retry(retryable=retryable, attempt=attempt):
                    await self.state.mark_retrying(
                        current.task_id, step.agent, attempt + 1
                    )
                    logger.info("Agent retry scheduled", extra={
                        "workflow_id": str(workflow_id), "task_id": str(current.task_id),
                        "step_id": step.step_id, "agent": step.agent.value,
                        "next_attempt": attempt + 1,
                    })
                    continue
                await self.state.fail_task(current.task_id, error)
                await self._remember(
                    workflow_id, current.task_id, step.agent, MemoryType.TASK_RESULT,
                    {"status": "failed", "error": error,
                     "execution": exc.metadata.model_dump(mode="json")
                     if isinstance(exc, OpenRouterExecutionError) else None},
                    relevant_agents=[AgentName.CEO], importance=5,
                )
                raise OrchestrationError(f"{step.step_id} failed: {exc}") from exc

    async def _review(
        self, root: Task, parent_id: UUID
    ) -> tuple[QAReview, AgentResult, Task]:
        qa_task = await self.state.create_child_task(
            parent_id, "Review specialist results against the user request", "qa", root.priority, []
        )
        await self.state.assign_task(qa_task.task_id, AgentName.QA)
        await self.state.start_task(qa_task.task_id)
        await self.state.start_agent_work(qa_task.task_id, AgentName.QA, "Checking requirements")
        try:
            result = await self._call(
                AgentName.QA, qa_task, "Review all completed work against the request.",
                {"phase": "qa_review"},
                workflow_id=parent_id,
            )
            review = QAReview.model_validate(result.output.get("review", result.output))
            await self.state.complete_task(qa_task.task_id, result)
            return review, result, qa_task
        except Exception as exc:
            await self.state.fail_task(qa_task.task_id, str(exc) or type(exc).__name__)
            raise

    async def _create_retry_task(
        self, root: Task, step: PlanStep, task_ids: dict[str, UUID]
    ) -> Task:
        original = await self.state.get_task(task_ids[step.step_id])
        dependencies = original.depends_on if original else []
        retry = await self.state.create_child_task(
            root.task_id, f"QA retry: {step.description}", step.agent.value,
            root.priority, dependencies,
            max_attempts=self.retry_policy.max_attempts_per_task,
        )
        return retry

    async def _call(
        self, agent: AgentName, task: Task, objective: str,
        context: dict[str, object], *, workflow_id: UUID | None = None,
        attempt: int = 1, allow_provider_retry: bool = True,
    ) -> AgentResult:
        package = await self.context_builder.build(
            task, agent, workflow_id or task.task_id, task_context=context
        )
        scoped_context = package.as_context()
        current_attempt = attempt
        while True:
            logger.info("Agent execution attempt", extra={
                "task_id": str(task.task_id), "agent": agent.value,
                "attempt": current_attempt,
            })
            agent_task = AgentTask(
                task_id=task.task_id, workflow_id=workflow_id or task.workflow_id,
                agent=agent, objective=objective,
                context=scoped_context, attempt=current_attempt,
            )
            try:
                async with self._agent_execution_locks[agent]:
                    result = await self.executor(agent, agent_task)
            except OpenRouterExecutionError as exc:
                await self.state.add_execution_record(task.task_id, exc.metadata)
                if (allow_provider_retry and self.retry_policy.may_retry(
                    retryable=exc.metadata.retryable, attempt=current_attempt
                )):
                    await self.state.mark_retrying(
                        task.task_id, agent, current_attempt + 1
                    )
                    await self.state.start_task(task.task_id, agent)
                    await self.state.start_agent_work(
                        task.task_id, agent, objective
                    )
                    logger.info("Provider retry scheduled", extra={
                        "task_id": str(task.task_id), "agent": agent.value,
                        "model": exc.metadata.model, "attempt": current_attempt + 1,
                        "error_type": exc.metadata.error_type,
                    })
                    current_attempt += 1
                    continue
                raise
            if result.agent != agent:
                raise ValueError(f"{agent.value} returned a result labeled {result.agent.value}")
            if result.execution is not None:
                await self.state.add_execution_record(task.task_id, result.execution)
            return result

    async def _remember(
        self, workflow_id: UUID, task_id: UUID, source_agent: AgentName | None,
        memory_type: MemoryType, content: dict[str, object], *,
        relevant_agents: list[AgentName], importance: int = 3,
    ) -> None:
        await self.memory.add(
            workflow_id=workflow_id, task_id=task_id, source_agent=source_agent,
            memory_type=memory_type, content=content, importance=importance,
            relevant_agents=relevant_agents,
        )

    async def _run_monitor(self, root: Task, workflow_id: UUID) -> AgentResult:
        """Run Creed's deterministic operations review against persisted state."""
        monitor_task = await self.state.create_child_task(
            root.task_id, "Monitor workflow execution and capture operational state",
            AgentName.MONITOR.value, root.priority, [],
        )
        try:
            await self.state.assign_task(monitor_task.task_id, AgentName.MONITOR)
            await self.state.start_task(monitor_task.task_id)
            await self.state.start_agent_work(
                monitor_task.task_id, AgentName.MONITOR, "Reviewing persisted workflow state"
            )
            report = await build_monitor_report(self.state)
            output = {
                "status": report.status,
                "active_agent_ids": [item.agent.value for item in report.active_agents],
                "retrying_agent_ids": [item.agent.value for item in report.retrying_agents],
                "waiting_task_ids": [str(item.task_id) for item in report.waiting_tasks],
                "failure_task_ids": [str(item.task_id) for item in report.failures],
                "workflow_progress": report.workflow_progress.get(str(workflow_id), 0),
                "latest_event_count": len(report.latest_events),
            }
            result = AgentResult(
                agent=AgentName.MONITOR,
                summary=(
                    f"Workflow operations check: {report.status}; "
                    f"{len(report.active_agents)} active agents, "
                    f"{len(report.failures)} failed tasks, "
                    f"{output['workflow_progress']}% recorded progress."
                ),
                output=output,
            )
            await self.state.complete_task(monitor_task.task_id, result)
            await self.state.add_agent_result(root.task_id, result)
            await self._remember(
                workflow_id, monitor_task.task_id, AgentName.MONITOR,
                MemoryType.TASK_RESULT,
                {"summary": result.summary, "output": result.output},
                relevant_agents=[AgentName.CEO], importance=4,
            )
            return result
        except Exception as exc:
            await self.state.fail_task(monitor_task.task_id, str(exc) or type(exc).__name__)
            raise

    async def _record_qa_review(
        self, review: QAReview, task_ids_by_step: dict[str, UUID]
    ) -> None:
        feedback = [*review.issues, *review.missing_requirements]
        if review.feedback_for_retry:
            feedback.append(review.feedback_for_retry)
        rejected = set(review.retry_step_ids)
        for step_id, task_id in task_ids_by_step.items():
            is_rejected = not review.passed and (
                not rejected or step_id in rejected
            )
            await self.state.record_qa_outcome(
                task_id, status="rejected" if is_rejected else "passed",
                feedback=feedback if is_rejected else [],
            )

    async def _block_dependents(
        self, failed_step: PlanStep, ordered: list[PlanStep],
        task_ids: dict[str, UUID], workflow_id: UUID, reason: str,
    ) -> None:
        blocked_ids = {failed_step.step_id}
        changed = True
        while changed:
            changed = False
            for step in ordered:
                if step.step_id not in blocked_ids and any(
                    dependency in blocked_ids for dependency in step.depends_on
                ):
                    blocked_ids.add(step.step_id)
                    changed = True
        for step in ordered:
            if step.step_id == failed_step.step_id or step.step_id not in blocked_ids:
                continue
            dependent_id = task_ids[step.step_id]
            dependent = await self.state.get_task(dependent_id)
            if dependent is None or dependent.status not in {
                TaskStatus.PENDING, TaskStatus.ASSIGNED,
            }:
                continue
            message = f"Blocked by failed prerequisite {failed_step.step_id}: {reason}"
            await self.state.block_task(dependent_id, message)
            await self._remember(
                workflow_id, dependent_id, step.agent, MemoryType.TASK_RESULT,
                {"status": "blocked", "error": message},
                relevant_agents=[AgentName.CEO], importance=5,
            )
            logger.warning("Dependent task blocked", extra={
                "task_id": str(dependent_id), "workflow_id": str(workflow_id),
                "agent": step.agent.value, "failed_prerequisite": failed_step.step_id,
            })

    @staticmethod
    def _dependency_order(plan: ExecutionPlan) -> list[PlanStep]:
        by_id = {step.step_id: step for step in plan.steps}
        unknown = {dep for step in plan.steps for dep in step.depends_on} - by_id.keys()
        if unknown:
            raise ValueError(f"Unknown plan dependencies: {sorted(unknown)}")
        remaining = {step.step_id: list(step.depends_on) for step in plan.steps}
        ordered: list[PlanStep] = []
        while remaining:
            ready = [sid for sid, deps in remaining.items() if all(dep not in remaining for dep in deps)]
            if not ready:
                raise ValueError("Plan dependencies contain a cycle")
            for sid in ready:
                ordered.append(by_id[sid])
                remaining.pop(sid)
        return ordered
