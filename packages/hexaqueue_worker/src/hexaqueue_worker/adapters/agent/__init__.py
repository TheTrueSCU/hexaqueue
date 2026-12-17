"""Compute worker daemon agent for pull-based distributed test slice execution."""

from __future__ import annotations

from hexaqueue_worker.adapters.agent.env import (
    _SHELL_METACHARACTERS,
    _WORKER_INTERNAL_ENV_KEYS,
    WorkerAgentConfig,
    _build_task_env,
    _find_uv_binary,
    _is_path_in_venv,
    _resolve_command_invocation,
    _sanitize_task_path,
    _terminate_process_group,
    _uv_project_cmd_prefix,
)
from hexaqueue_worker.adapters.agent.worker import WorkerAgent, main

__all__ = [
    "_build_task_env",
    "_find_uv_binary",
    "_is_path_in_venv",
    "_resolve_command_invocation",
    "_sanitize_task_path",
    "_SHELL_METACHARACTERS",
    "_terminate_process_group",
    "_uv_project_cmd_prefix",
    "_WORKER_INTERNAL_ENV_KEYS",
    "main",
    "WorkerAgent",
    "WorkerAgentConfig",
]
