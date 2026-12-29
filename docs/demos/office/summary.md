# Summary — Cross-Surface & RBAC Matrix

All six chapters run hermetically against the shared `office_stack` fixture and `AsyncWorkerPool`/`ThreadedWorkerPool` helpers, verifying real HTTP auth, SQLite persistence, RBAC boundaries, and synchronized CLI + Dashboard state.

| Chapter | Lead Persona | Primary Flow | Key Features Verified |
|---|---|---|---|
| [1. Morning Prep](01-morning-prep.md) | `bob` (`admin`) | `CLI → Dashboard` | Baseline `hq nodes`, live-join `fe-pool-01`, `QUARANTINED` bundle |
| [2. Dev Work](02-dev-work.md) | `frank`, `grace` (`user`) | `Dashboard ↔ CLI` | Admin tab denied, empty Profile → `hq auth login` → live CLI session, `PERSONAL` join, FE/BE runs |
| [3. Team Lead Triage](03-lead-triage.md) | `dave`, `eve` (`team_lead`) | `Dashboard → CLI` | Per-team CLI scoping, `403` cross-team denial, cancel preview run |
| [4. Cross-Team Balancing](04-cross-team.md) | `alice` (M:N `team_lead`) | `Dashboard ↔ CLI` | Dual-team `lead` parity across Profile, CLI, and **Teams & Memberships** |
| [5. Budget & Flow Audit](05-finops-audit.md) | `carol` (`finops`) | `Dashboard → CLI` | Gantt, flow metrics, `/v1/budget/strategy`, read-only mutation denial |
| [6. End-of-Day Wind-Down](06-wind-down.md) | `bob`, `frank` | `CLI → Dashboard` | `frank-laptop` disconnect, idle `hq nodes` & `hq stat` checks |

---

[← Chapter 6: End-of-Day Wind-Down](06-wind-down.md) · [Back to Chapter 0](index.md)
