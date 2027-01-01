"""Budget-aware OCI instance pool autoscaler engine."""

import contextlib
import time
from collections.abc import Callable, Sequence

from hexastack_core.adapters.circuit_breaker.in_memory import InMemoryCircuitBreaker
from hexastack_core.ports.circuit_breaker import CircuitBreakerPort, CircuitState
from hexastack_core.ports.notification import NotificationPriority

from hexaqueue_core.domain.config import CspProvider
from hexaqueue_core.domain.exceptions import HexaqueueError
from hexaqueue_core.domain.notification import NotificationAlertCategory
from hexaqueue_core.domain.pool import (
    AutoscalerDecision,
    InstancePoolState,
    PoolScaleRequest,
)
from hexaqueue_core.ports.budget import BudgetAccountingPort
from hexaqueue_core.ports.mesh import MeshAuthKeyPort
from hexaqueue_core.ports.pool import InstancePoolGovernorPort
from hexaqueue_server.domain.autoscaler.policy import (
    CreditPacingPolicy,
)


class BudgetAwareInstancePoolAutoscaler:
    """Autoscaler governing instance pool capacity based on queue depth and spend caps."""

    def __init__(
        self,
        governors: dict[str, InstancePoolGovernorPort] | None = None,
        budget_port: BudgetAccountingPort | None = None,
        min_budget_reserve: float = 1.0,
        scale_up_grace_seconds: float = 180.0,
        circuit_cooldown_seconds: float = 300.0,
        circuit_breaker: CircuitBreakerPort | None = None,
        credit_pacing: CreditPacingPolicy | None = None,
        alert_callback: Callable[..., object] | None = None,
        mesh_key_minter: MeshAuthKeyPort | None = None,
        mesh_providers: frozenset[CspProvider] | None = None,
    ) -> None:
        """Initialize autoscaler engine.

        Args:
            governors: Mapping of pool_id to its corresponding InstancePoolGovernorPort.
            budget_port: Optional BudgetAccountingPort for credit balance checks.
            min_budget_reserve: Minimum available credits required before scale-out.
            scale_up_grace_seconds: Seconds allowed for a scaled-out pool with 0 ready
                nodes to boot at least one instance before tripping the circuit breaker.
            circuit_cooldown_seconds: Base cooldown seconds before retrying scale-out
                after a circuit breaker trip.
            circuit_breaker: Optional Hexastack ``CircuitBreakerPort`` implementation
                (defaults to ``InMemoryCircuitBreaker(failure_threshold=1,
                recovery_timeout_seconds=circuit_cooldown_seconds)``).
            credit_pacing: Optional ``CreditPacingPolicy`` metering promotional credits
                over their remaining lifetime and locking burst pools to 0 upon expiry.
            alert_callback: Optional callback invoked for circuit/budget operational alerts.
            mesh_key_minter: Optional ``MeshAuthKeyPort`` used to mint fresh single-use
                ephemeral worker keys on each ``SCALE_UP`` action.
            mesh_providers: Optional set of ``CspProvider`` values requiring Tailscale
                keys on scale-up. Defaults to cross-cloud providers
                (``GCP``, ``AWS``, ``AZURE``), keeping private-VCN OCI fast-path clean.
        """
        self._governors = governors or {}
        self._budget_port = budget_port
        self._min_budget_reserve = min_budget_reserve
        self._scale_up_grace_seconds = scale_up_grace_seconds
        self._circuit_cooldown_seconds = circuit_cooldown_seconds
        self._circuit_breaker: CircuitBreakerPort = (
            circuit_breaker
            or InMemoryCircuitBreaker(
                failure_threshold=1,
                recovery_timeout_seconds=circuit_cooldown_seconds,
            )
        )
        self._credit_pacing = (
            credit_pacing
            if credit_pacing is not None
            else CreditPacingPolicy.from_env()
        )
        self._scale_up_started_at: dict[str, float] = {}
        self._circuit_tripped_until: dict[str, float] = {}
        self._circuit_reasons: dict[str, str] = {}
        self._circuit_trip_counts: dict[str, int] = {}
        self._budget_alert_states: dict[str, str] = {}
        self._alert_callback = alert_callback
        self._mesh_key_minter = mesh_key_minter
        self._mesh_providers = (
            mesh_providers
            if mesh_providers is not None
            else frozenset({CspProvider.GCP, CspProvider.AWS, CspProvider.AZURE})
        )

    def set_alert_callback(self, callback: Callable[..., object] | None) -> None:
        """Attach an operational alert callback (e.g. NotificationDispatcher.dispatch_ops_alert)."""
        self._alert_callback = callback

    def _emit_alert(
        self,
        category: NotificationAlertCategory,
        dedup_key: str,
        title: str,
        body: str,
        *,
        priority: NotificationPriority = NotificationPriority.HIGH,
        tags: list[str] | None = None,
    ) -> None:
        """Invoke alert callback safely without propagating notification errors."""
        if self._alert_callback is None:
            return
        try:
            self._alert_callback(
                category,
                dedup_key,
                title,
                body,
                priority=priority,
                tags=tags,
            )
        except Exception:  # noqa: BLE001
            return

    def _emit_budget_alert_if_changed(
        self,
        pool_id: str,
        state_key: str,
        dedup_key: str,
        title: str,
        body: str,
    ) -> None:
        """Emit a budget alert only when the pool's budget-throttle state changes."""
        if self._budget_alert_states.get(pool_id) == state_key:
            return
        self._budget_alert_states[pool_id] = state_key
        self._emit_alert(
            NotificationAlertCategory.BUDGET,
            dedup_key,
            title,
            body,
            priority=NotificationPriority.HIGH,
            tags=["budget", "throttle", "hexaqueue"],
        )

    def _clear_budget_alert_if_recovered(
        self,
        pool: InstancePoolState,
        available_budget: float | None,
    ) -> None:
        """Clear latched budget-alert state once pacing and reserve allow scaling."""
        if pool.pool_id not in self._budget_alert_states:
            return
        paced_ok = (
            self._credit_pacing is None
            or self._credit_pacing.recommended_max_nodes(hard_ceiling=pool.max_nodes)
            > 0
        )
        reserve_ok = (
            available_budget is None or available_budget >= self._min_budget_reserve
        )
        if paced_ok and reserve_ok:
            self._budget_alert_states.pop(pool.pool_id, None)

    @property
    def credit_pacing(self) -> CreditPacingPolicy | None:
        """Return the active credit pacing policy, if configured."""
        return self._credit_pacing

    def set_credit_pacing(self, policy: CreditPacingPolicy | None) -> None:
        """Replace the active credit pacing policy and budget strategy at runtime.

        Args:
            policy: New ``CreditPacingPolicy`` instance, or ``None`` to disable
                credit pacing and defer solely to pool limits and ``BudgetAccountingPort``.

        Notes/Architectural Intent:
            Allows live controller APIs and operators to swap between
            ``BudgetStrategyMode`` strategies (e.g., ``LINEAR_CREDIT_PACING``,
            ``FREE_TIER_ONLY``, ``FIXED_DAILY_CAP``) without restarting the daemon.
        """
        self._credit_pacing = policy

    def get_pool_circuit_status(
        self, pool_id: str, now: float | None = None
    ) -> dict[str, object]:
        """Return current circuit-breaker state for a governed pool.

        Args:
            pool_id: Target pool identifier.
            now: Optional monotonic/epoch timestamp override.

        Returns:
            Dictionary with ``state`` (``"CLOSED"``, ``"OPEN"``, or ``"HALF_OPEN"``),
            ``reason``, ``retry_after_seconds``, and ``trip_count``.
        """
        ts = time.time() if now is None else now
        until = self._circuit_tripped_until.get(pool_id, 0.0)
        cb_state = self._circuit_breaker.state(pool_id)
        if until > ts or cb_state == CircuitState.OPEN:
            return {
                "state": "OPEN",
                "reason": self._circuit_reasons.get(
                    pool_id, "Pool scale-up circuit breaker tripped"
                ),
                "retry_after_seconds": round(max(0.0, until - ts), 1),
                "trip_count": self._circuit_trip_counts.get(pool_id, 1),
            }
        state_label = "HALF_OPEN" if cb_state == CircuitState.HALF_OPEN else "CLOSED"
        return {
            "state": state_label,
            "reason": None,
            "retry_after_seconds": 0.0,
            "trip_count": self._circuit_trip_counts.get(pool_id, 0),
        }

    def trip_circuit(
        self,
        pool_id: str,
        reason: str,
        *,
        now: float | None = None,
    ) -> None:
        """Trip the scale-up circuit breaker for ``pool_id`` via CircuitBreakerPort."""
        ts = time.time() if now is None else now
        self._circuit_breaker.record_failure(pool_id, HexaqueueError(reason))
        trips = self._circuit_trip_counts.get(pool_id, 0) + 1
        self._circuit_trip_counts[pool_id] = trips
        backoff = min(3600.0, self._circuit_cooldown_seconds * (2 ** (trips - 1)))
        self._circuit_tripped_until[pool_id] = ts + backoff
        self._circuit_reasons[pool_id] = reason
        self._scale_up_started_at.pop(pool_id, None)
        self._emit_alert(
            NotificationAlertCategory.OPS_CRITICAL,
            f"circuit-open:{pool_id}",
            f"[Hexaqueue] Burst Pool Circuit OPEN ({pool_id})",
            f"Pool {pool_id} tripped circuit breaker (trips={trips}, cooldown={backoff:.0f}s): {reason}",
            priority=NotificationPriority.HIGH,
            tags=["circuit", "ops_critical", "hexaqueue"],
        )

    def reset_circuit(self, pool_id: str) -> None:
        """Reset circuit breaker state via CircuitBreakerPort once pool recovers."""
        was_tripped = (
            pool_id in self._circuit_tripped_until or pool_id in self._circuit_reasons
        )
        self._circuit_breaker.record_success(pool_id)
        self._circuit_breaker.reset(pool_id)
        self._circuit_tripped_until.pop(pool_id, None)
        self._circuit_reasons.pop(pool_id, None)
        self._circuit_trip_counts.pop(pool_id, None)
        self._scale_up_started_at.pop(pool_id, None)
        if was_tripped:
            self._emit_alert(
                NotificationAlertCategory.OPS_INFO,
                f"circuit-closed:{pool_id}",
                f"[Hexaqueue] Burst Pool Circuit CLOSED ({pool_id})",
                f"Pool {pool_id} circuit breaker recovered and reset to CLOSED.",
                priority=NotificationPriority.NORMAL,
                tags=["circuit", "recovery", "hexaqueue"],
            )

    def register_governor(
        self, pool_id: str, governor: InstancePoolGovernorPort
    ) -> None:
        """Register a pool governor adapter.

        Args:
            pool_id: Unique pool identifier.
            governor: InstancePoolGovernorPort implementation.
        """
        self._governors[pool_id] = governor

    def evaluate_scaling(
        self,
        pool: InstancePoolState,
        pending_jobs: int,
        running_jobs: int = 0,
        available_budget: float | None = None,
    ) -> AutoscalerDecision:
        """Compute an autoscaling decision based on queue backlog and available budget.

        Args:
            pool: Current pool state snapshot.
            pending_jobs: Number of queued jobs matching pool capability tags.
            running_jobs: Number of currently executing jobs in this pool.
            available_budget: Available credits from tenant account, if known.

        Returns:
            AutoscalerDecision with action, target nodes, and justification.
        """
        if pending_jobs > 0:
            effective_max = pool.max_nodes
            if self._credit_pacing is not None:
                paced_max = self._credit_pacing.recommended_max_nodes(
                    hard_ceiling=pool.max_nodes
                )
                if paced_max <= 0:
                    strategy_label = self._credit_pacing.strategy.value
                    if pool.current_nodes > 0:
                        return AutoscalerDecision(
                            pool_id=pool.pool_id,
                            action="SCALE_DOWN",
                            current_nodes=pool.current_nodes,
                            target_nodes=0,
                            pending_jobs=pending_jobs,
                            reason=(
                                f"Budget strategy {strategy_label} allows 0 nodes "
                                "(window expired, free-tier lock, or reserve reached); "
                                "scaling burst pool to 0"
                            ),
                        )
                    budget_reason = (
                        f"Scale-up throttled by budget strategy {strategy_label}: "
                        "burst ceiling is 0"
                    )
                    self._emit_budget_alert_if_changed(
                        pool.pool_id,
                        f"throttle:{strategy_label}",
                        f"budget-throttle:{pool.pool_id}",
                        f"[Hexaqueue] Budget Throttled ({pool.pool_id})",
                        budget_reason,
                    )
                    return AutoscalerDecision(
                        pool_id=pool.pool_id,
                        action="THROTTLED_BUDGET",
                        current_nodes=pool.current_nodes,
                        target_nodes=0,
                        pending_jobs=pending_jobs,
                        reason=budget_reason,
                    )
                effective_max = min(effective_max, paced_max)

            if effective_max <= 0 and pool.current_nodes > 0:
                return AutoscalerDecision(
                    pool_id=pool.pool_id,
                    action="SCALE_DOWN",
                    current_nodes=pool.current_nodes,
                    target_nodes=0,
                    pending_jobs=pending_jobs,
                    reason="Pool ceiling is 0 (HEXAQUEUE_OCI_MAX_POOL_SIZE=0); scaling down to 0",
                )
            if pool.current_nodes >= effective_max:
                return AutoscalerDecision(
                    pool_id=pool.pool_id,
                    action="NOOP",
                    current_nodes=pool.current_nodes,
                    target_nodes=pool.current_nodes,
                    pending_jobs=pending_jobs,
                    reason=f"Pool at maximum capacity ceiling ({effective_max})",
                )

            if (
                available_budget is not None
                and available_budget < self._min_budget_reserve
            ):
                reserve_reason = (
                    f"Scale-up throttled: available budget {available_budget:.2f} "
                    f"below required reserve {self._min_budget_reserve:.2f}"
                )
                self._emit_budget_alert_if_changed(
                    pool.pool_id,
                    "reserve",
                    f"budget-reserve:{pool.pool_id}",
                    f"[Hexaqueue] Budget Reserve Reached ({pool.pool_id})",
                    reserve_reason,
                )
                return AutoscalerDecision(
                    pool_id=pool.pool_id,
                    action="THROTTLED_BUDGET",
                    current_nodes=pool.current_nodes,
                    target_nodes=pool.current_nodes,
                    pending_jobs=pending_jobs,
                    reason=reserve_reason,
                )

            self._clear_budget_alert_if_recovered(pool, available_budget)
            target = min(
                effective_max, max(pool.min_nodes, pool.current_nodes + pending_jobs)
            )
            return AutoscalerDecision(
                pool_id=pool.pool_id,
                action="SCALE_UP",
                current_nodes=pool.current_nodes,
                target_nodes=target,
                pending_jobs=pending_jobs,
                reason=f"Scale-up requested for {pending_jobs} queued jobs",
            )

        self._clear_budget_alert_if_recovered(pool, available_budget)
        if running_jobs == 0 and pool.current_nodes > pool.min_nodes:
            return AutoscalerDecision(
                pool_id=pool.pool_id,
                action="SCALE_DOWN",
                current_nodes=pool.current_nodes,
                target_nodes=pool.min_nodes,
                pending_jobs=0,
                reason=f"Queue drained and idle, scaling down to floor ({pool.min_nodes})",
            )

        return AutoscalerDecision(
            pool_id=pool.pool_id,
            action="NOOP",
            current_nodes=pool.current_nodes,
            target_nodes=pool.current_nodes,
            pending_jobs=0,
            reason="Pool capacity matches current demand",
        )

    async def reconcile_pool(
        self,
        pool_id: str,
        pending_jobs: int,
        running_jobs: int = 0,
        tenant_id: str | None = None,
        now: float | None = None,
        pool_state: InstancePoolState | None = None,
    ) -> AutoscalerDecision:
        """Evaluate and apply scaling decision to the target pool governor.

        Args:
            pool_id: Unique pool identifier.
            pending_jobs: Number of queued jobs matching pool capability tags.
            running_jobs: Number of currently executing jobs in this pool.
            tenant_id: Optional tenant identifier for budget accounting checks.
            now: Optional epoch timestamp override for deterministic testing.
            pool_state: Optional pre-fetched InstancePoolState snapshot to avoid redundant CSP calls.

        Returns:
            Applied AutoscalerDecision.

        Raises:
            HexaqueueError: If no governor is registered for the specified pool_id.
        """
        governor = self._governors.get(pool_id)
        if governor is None:
            msg = f"No governor registered for pool '{pool_id}'"
            raise HexaqueueError(msg)

        ts = time.time() if now is None else now
        resolved_state = (
            await governor.get_pool_state(pool_id) if pool_state is None else pool_state
        )

        if resolved_state.ready_nodes > 0:
            self.reset_circuit(pool_id)
        elif resolved_state.desired_nodes > 0 and resolved_state.ready_nodes == 0:
            started = self._scale_up_started_at.setdefault(pool_id, ts)
            if ts - started >= self._scale_up_grace_seconds:
                stall_reason = (
                    f"Pool scale-up stalled for {ts - started:.0f}s with "
                    f"desired={resolved_state.desired_nodes}, ready=0; tripping circuit breaker and scaling to 0"
                )
                self.trip_circuit(pool_id, stall_reason, now=ts)
                with contextlib.suppress(Exception):
                    await governor.scale_pool(
                        PoolScaleRequest(
                            pool_id=pool_id,
                            target_nodes=resolved_state.min_nodes,
                            reason=stall_reason,
                        )
                    )
                return AutoscalerDecision(
                    pool_id=pool_id,
                    action="SCALE_DOWN",
                    current_nodes=resolved_state.current_nodes,
                    target_nodes=resolved_state.min_nodes,
                    pending_jobs=pending_jobs,
                    reason=stall_reason,
                )

        circuit = self.get_pool_circuit_status(pool_id, now=ts)
        if circuit["state"] == "OPEN" and pending_jobs > 0:
            return AutoscalerDecision(
                pool_id=pool_id,
                action="NOOP",
                current_nodes=resolved_state.current_nodes,
                target_nodes=resolved_state.min_nodes,
                pending_jobs=pending_jobs,
                reason=f"Circuit breaker OPEN ({circuit['reason']}); retry in {circuit['retry_after_seconds']}s",
            )

        available_budget: float | None = None
        if self._budget_port is not None and tenant_id is not None:
            account = await self._budget_port.get_account(tenant_id)
            available_budget = account.available_balance

        decision = self.evaluate_scaling(
            pool=resolved_state,
            pending_jobs=pending_jobs,
            running_jobs=running_jobs,
            available_budget=available_budget,
        )

        if decision.action in ("SCALE_UP", "SCALE_DOWN"):
            mesh_auth_key = None
            if (
                decision.action == "SCALE_UP"
                and self._mesh_key_minter is not None
                and resolved_state.provider in self._mesh_providers
            ):
                minted = await self._mesh_key_minter.mint_worker_key(
                    description=f"hq-scale-up:{pool_id}",
                )
                mesh_auth_key = minted.key

            try:
                await governor.scale_pool(
                    PoolScaleRequest(
                        pool_id=pool_id,
                        target_nodes=decision.target_nodes,
                        reason=decision.reason,
                        mesh_auth_key=mesh_auth_key,
                    )
                )
                if decision.action == "SCALE_UP" and resolved_state.ready_nodes == 0:
                    self._scale_up_started_at.setdefault(pool_id, ts)
                elif decision.action == "SCALE_DOWN":
                    self._scale_up_started_at.pop(pool_id, None)
            except Exception as exc:
                err_str = str(exc)
                if any(
                    tok in err_str.lower()
                    for tok in (
                        "out of host capacity",
                        "limitexceeded",
                        "quota",
                        "outofcapacity",
                    )
                ):
                    self.trip_circuit(
                        pool_id,
                        f"CSP capacity exhausted during scale-up: {err_str}",
                        now=ts,
                    )
                    return AutoscalerDecision(
                        pool_id=pool_id,
                        action="NOOP",
                        current_nodes=resolved_state.current_nodes,
                        target_nodes=resolved_state.current_nodes,
                        pending_jobs=pending_jobs,
                        reason=f"Circuit breaker tripped: {err_str}",
                    )
                raise

        return decision

    def has_active_reconciliation_work(
        self,
        pool_ids: Sequence[str],
        now: float | None = None,
    ) -> bool:
        """Return True if any pool has an active scale-up or non-CLOSED circuit breaker.

        Args:
            pool_ids: Pool identifiers monitored by the reconciler.
            now: Optional epoch timestamp override for deterministic testing.

        Returns:
            True when periodic reconciliation should evaluate capacity recovery or stalls.
        """
        ts = time.time() if now is None else now
        for pid in pool_ids:
            if pid in self._scale_up_started_at:
                return True
            if self.get_pool_circuit_status(pid, now=ts)["state"] != "CLOSED":
                return True
        return False

    @staticmethod
    def _pool_capacity_contributed(
        decision: AutoscalerDecision,
        pool_state: InstancePoolState,
    ) -> int:
        """Compute node capacity supplied by one priority pool step."""
        if decision.action == "SCALE_DOWN":
            return 0
        if "tripped" in decision.reason.lower():
            return 0
        if (
            decision.action == "SCALE_UP"
            or pool_state.ready_nodes > 0
            or pool_state.desired_nodes > 0
        ):
            return max(decision.target_nodes, pool_state.ready_nodes)
        return 0

    async def _reconcile_priority_scale_down(
        self,
        pool_ids: Sequence[str],
        running_jobs: int,
        tenant_id: str | None,
        now: float | None,
    ) -> list[AutoscalerDecision]:
        """Scale down or sweep every registered priority pool when queue is empty."""
        decisions: list[AutoscalerDecision] = []
        for pid in pool_ids:
            if pid not in self._governors:
                continue
            try:
                dec = await self.reconcile_pool(
                    pool_id=pid,
                    pending_jobs=0,
                    running_jobs=running_jobs,
                    tenant_id=tenant_id,
                    now=now,
                )
            except Exception as exc:
                dec = AutoscalerDecision(
                    pool_id=pid,
                    action="NOOP",
                    current_nodes=0,
                    target_nodes=0,
                    pending_jobs=0,
                    reason=f"Pool evaluation error ({type(exc).__name__}): {exc}; continuing",
                )
            decisions.append(dec)
        return decisions

    async def _reconcile_priority_pool_step(
        self,
        pid: str,
        remaining: int,
        running_jobs: int,
        tenant_id: str | None,
        ts: float,
    ) -> tuple[AutoscalerDecision | None, int]:
        """Evaluate one pool in priority order and return decision plus new remaining backlog."""
        governor = self._governors.get(pid)
        if governor is None:
            return None, remaining

        circuit = self.get_pool_circuit_status(pid, now=ts)
        has_active_scale_up = pid in self._scale_up_started_at
        if circuit["state"] == "OPEN" and not has_active_scale_up:
            return (
                AutoscalerDecision(
                    pool_id=pid,
                    action="NOOP",
                    current_nodes=0,
                    target_nodes=0,
                    pending_jobs=remaining,
                    reason=f"Circuit breaker OPEN ({circuit['reason']}); retry in {circuit['retry_after_seconds']}s",
                ),
                remaining,
            )

        if not has_active_scale_up and remaining <= 0:
            return None, remaining

        pool_state = await governor.get_pool_state(pid)
        stalled_candidate = pool_state.desired_nodes > 0 and pool_state.ready_nodes == 0
        if circuit["state"] == "OPEN" and not stalled_candidate:
            return (
                AutoscalerDecision(
                    pool_id=pid,
                    action="NOOP",
                    current_nodes=pool_state.current_nodes,
                    target_nodes=pool_state.min_nodes,
                    pending_jobs=remaining,
                    reason=f"Circuit breaker OPEN ({circuit['reason']}); retry in {circuit['retry_after_seconds']}s",
                ),
                remaining,
            )

        if not stalled_candidate and remaining <= 0:
            return None, remaining

        if not stalled_candidate and pool_state.ready_nodes == 0:
            checker = getattr(governor, "check_pool_capacity", None)
            if callable(checker):
                has_cap = await checker(pid)
                if not has_cap:
                    return (
                        AutoscalerDecision(
                            pool_id=pid,
                            action="NOOP",
                            current_nodes=pool_state.current_nodes,
                            target_nodes=pool_state.current_nodes,
                            pending_jobs=remaining,
                            reason=f"Host capacity unavailable in pool {pid}; trying next fallback pool",
                        ),
                        remaining,
                    )

        dec = await self.reconcile_pool(
            pool_id=pid,
            pending_jobs=max(0, remaining),
            running_jobs=running_jobs,
            tenant_id=tenant_id,
            now=ts,
            pool_state=pool_state,
        )
        contributed = self._pool_capacity_contributed(dec, pool_state)
        return dec, max(0, remaining - contributed)

    async def reconcile_priority_pools(
        self,
        pool_ids: Sequence[str],
        pending_jobs: int,
        running_jobs: int = 0,
        tenant_id: str | None = None,
        now: float | None = None,
    ) -> list[AutoscalerDecision]:
        """Reconcile ordered fallback pools (`A1 -> A4 -> E5`) with capacity probing.

        Args:
            pool_ids: Ordered sequence of pool IDs from highest to lowest preference.
            pending_jobs: Total pending slice backlog.
            running_jobs: Currently executing job/lease count.
            tenant_id: Optional tenant ID for budget ledger evaluation.
            now: Optional epoch timestamp override for deterministic testing.

        Returns:
            List of applied AutoscalerDecision objects in priority order.

        Notes/Architectural Intent:
            Probes host capacity before attempting scale-up on preferred Always-Free/ARM64
            pools so exhausted ADs immediately spill over to fallback x86_64 pools instead
            of stalling CI queues behind a single baseline node. Isolates per-pool errors
            so a transient CSP error on one pool never aborts downstream fallback pools.
        """
        ts = time.time() if now is None else now
        if pending_jobs <= 0:
            return await self._reconcile_priority_scale_down(
                pool_ids=pool_ids,
                running_jobs=running_jobs,
                tenant_id=tenant_id,
                now=ts,
            )

        decisions: list[AutoscalerDecision] = []
        remaining = pending_jobs
        for pid in pool_ids:
            try:
                dec, remaining = await self._reconcile_priority_pool_step(
                    pid=pid,
                    remaining=remaining,
                    running_jobs=running_jobs,
                    tenant_id=tenant_id,
                    ts=ts,
                )
            except Exception as exc:
                dec = AutoscalerDecision(
                    pool_id=pid,
                    action="NOOP",
                    current_nodes=0,
                    target_nodes=0,
                    pending_jobs=remaining,
                    reason=f"Pool evaluation error ({type(exc).__name__}): {exc}; continuing",
                )
            if dec is not None:
                decisions.append(dec)
        return decisions
