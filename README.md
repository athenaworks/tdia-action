# TDIA Technical Debt Scan

Scan your repository for technical debt with [TDIA](https://tdia.athenaworks.com) on every push
or pull request. The scan runs on TDIA's servers. This Action packs the checked-out code, sends
it to your TDIA workspace, waits for the result, and reports it on the job and on the pull
request. It can also fail the job when a finding reaches a severity you choose.

## Set it up in 5 minutes

You need a TDIA workspace and to be one of its admins.

1. **Create an API key.** In TDIA, open the user menu, then **Workspace settings > General >
   API keys** ([direct link](https://tdia.athenaworks.com/settings/workspace/general)). Name the key
   (for example `GitHub`), click **Create key** and copy it. It is shown only once.
2. **Store it in GitHub.** In your repository, open **Settings > Secrets and variables > Actions >
   New repository secret**. Name: `TDIA_API_KEY`. Value: the key.
3. **Add the workflow.** Create `.github/workflows/tdia.yml`:

```yaml
name: TDIA
on:
  pull_request:
  push:
    branches: [main]

permissions:
  contents: read
  pull-requests: write   # only needed for the pull request comment

jobs:
  tdia:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - uses: athenaworks/tdia-action@v1
        with:
          api-key: ${{ secrets.TDIA_API_KEY }}
          fail-on-severity: high   # optional: leave out to never fail the job on findings
```

Push it. The job log and the job summary show the result with a link to the full report in
TDIA, and pull requests get one comment that is updated on every new push.

## Inputs

| Input | Required | Default | What it does |
|---|---|---|---|
| `api-key` | yes | | Your workspace API key. Always pass it from a secret. |
| `tdia-url` | no | `https://tdia.athenaworks.com` | Your TDIA address. Change it only if your workspace is on another TDIA server. |
| `fail-on-severity` | no | empty | Fail the job when any finding is at or above this severity: `critical`, `high`, `medium` or `low`. Empty: never fail on findings. |
| `post-pr-comment` | no | `true` | Post, or update, one comment with the result on the pull request. |
| `github-token` | no | the workflow token | Used only to post that comment. |
| `wait-minutes` | no | `30` | How many minutes to wait for the scan before the job fails. The scan itself keeps running in TDIA. |

## Outputs

| Output | What it holds |
|---|---|
| `scan-url` | Link to the scan in TDIA. |
| `findings` | Number of findings. |
| `critical` | Number of critical findings. |
| `high` | Number of high findings. |

Example: `${{ steps.tdia.outputs.high }}` when the step has `id: tdia`.

## What is sent, and what is not

The files `actions/checkout` put in the workspace are zipped and uploaded, following the same
rules as uploading a folder in TDIA:

- **Left out:** folders TDIA never reads, wherever they appear. TDIA's server supplies the list,
  so it always matches what the scanner skips. Today it is `node_modules`, `.venv`, `venv`,
  `__pycache__`, `build`, `dist`, `.mypy_cache`, `.pytest_cache` and `.ruff_cache`. Each left-out
  folder is listed with its file count in the job log and in the scan.
- **Never sent:** the `.git` folder (so no git history) and symbolic links.
- **Limits** (also supplied by the server): 50,000 files, 2 GB before compression and 200 MB
  compressed. The job stops with a clear message before uploading anything over them.

## Privacy

- The code is used for this scan only. TDIA deletes the uploaded files when the scan ends.
- The findings (file paths, line numbers, short code excerpts and explanations) are kept in your
  workspace, where every member can see scans started by the Action.
- If your workspace has the AI review on, parts of the code are sent to Anthropic's API for
  analysis. A secret TDIA detects in the code is masked before it is sent or stored.
- The API key can only start scans and read their status and report. Revoke it in TDIA at any
  time.

## Good to know

- If the TDIA GitHub App is already installed on this repository, you do not need this Action:
  the App already scans every push and pull request. Using both scans the same code twice.
- Each run counts toward your workspace's daily scan limit. If it is reached, the job fails
  with a message saying when it resets.
- Pull requests from forks do not receive repository secrets, so the Action cannot run there.
- Runs on Linux and macOS runners (it needs `python3`, which GitHub-hosted runners have). No
  other dependencies.
- If the pull request comment cannot be posted (for example without `pull-requests: write`), the
  job shows a warning and does not fail.

## Troubleshooting

| Message | What to do |
|---|---|
| `The api-key input is missing or is not a TDIA API key` | Check the secret name is `TDIA_API_KEY` and the workflow passes it. |
| `TDIA answered 401` | The key was revoked or mistyped. Create a new one. |
| `TDIA answered 429` | The daily scan limit is reached, or another upload is running. Try again later. |
| `Could not reach TDIA` | Check `tdia-url`, or try again in a few minutes. |
| `The scan did not finish within 30 minutes` | Raise `wait-minutes`. The result is still in TDIA at the link shown. |

## Support

Questions or problems: [athenaworks.com/contact-us](https://athenaworks.com/contact-us/?interest=tdia).

## License

MIT. This license covers this connector only, not TDIA.
