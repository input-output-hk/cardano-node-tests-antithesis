# Copilot POC

When an Antithesis workflow on `main` fails or times out, Copilot automatically
analyzes its available evidence and creates or updates a GitHub ticket.
Successful and cancelled runs are skipped. No PRs or paid runs are created.

## Set up once

1. In your personal GitHub settings, create a **fine-grained token** with your
   personal account as owner, public repository access, and the account permission
   **Copilot Requests**. No repository write permissions are needed.
2. In this repository's **Settings → Secrets and variables → Actions**, save it
   as **`COPILOT_POC_TOKEN`**. Never commit or share the token.

Copilot Free quotas apply. Check your allowance and spending settings before use.
[GitHub authentication guide](https://docs.github.com/en/copilot/how-tos/copilot-cli/set-up-copilot-cli/authenticate-copilot-cli).

## Read the result or replay a run

The ticket appears in **Issues**. The **Antithesis Copilot POC** workflow's
**publish** job also links to it. Analysis starts after Antithesis completes;
its own evidence collection does not need to wait for the separate collector.

To analyze an older run manually:

1. Open **Actions → Antithesis Copilot POC → Run workflow**.
2. Enter a completed **Antithesis run ID**, such as `45625243551`,
   not the evidence collector's run ID.
3. Open the **publish** job's summary and follow the analysis ticket link.
   Rerunning analysis updates the same ticket for that source run attempt,
   preserving notes outside the generated section. Supporting evidence and usage
   remain in the `antithesis-copilot-poc-…` artifact.

Or use:

```bash
gh workflow run antithesis-copilot-poc.yaml -f run_id=45625243551
```

## Keep in mind

- One tool-free response, a five-minute timeout, and no automatic retry.
  Each automatic analysis uses your Copilot allowance; the timeout is not a billing cap.
- Conway and Leios tests stay unchanged.
- Missing logs, expired artifacts and truncated context limit the diagnosis.
  Source excerpts come from the tested commit; pinned image contents still
  require separate verification.
- Treat the analysis as a suggestion to investigate, not a confirmed fix.
- Ticket publishing uses the built-in Actions token in a separate job.
  Your personal Copilot token needs no extra permissions.

Local checks, without an AI request:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -p 'test_antithesis*.py'
actionlint .github/workflows/antithesis-copilot-poc.yaml
```
