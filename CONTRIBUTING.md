# Contributing

## Branches

| Branch | Purpose | Accepts pull requests from |
|---|---|---|
| `develop` | Integration branch. Open pull requests here. | anyone: contributors from a branch here, everyone else from a fork |
| `preprod` | Release candidate. | the code owner only: `develop`, or `main` to bring a hotfix back |
| `main` | Released code. | the code owner only: `preprod`, or `hotfix/*` for urgent fixes |

Pull requests into `preprod` or `main` from anyone else are closed automatically. Nobody pushes to `develop`,
`preprod` or `main` directly: contributors push their own branches to this repository, and everyone else
works from a fork. A pull request merges only when CI passes (Branch policy, Python, End to end, Coverage,
Dependency review, CodeQL and CodeRabbit), every review thread is resolved, and the code owner has approved
it; only the code owner merges. Reviews are requested from the code owner automatically. After a `hotfix/*`
merges into `main`, bring it back with pull requests from `main` into `preprod` and `develop`.

## Reviews

[CodeRabbit](https://coderabbit.ai) reviews each pull request into `develop` and `main`. Fix what it finds,
or reply to say why not, then resolve the thread. Mention `@coderabbitai` in a comment to ask it something;
if no review appears, comment `@coderabbitai review`. Its comments don't replace the code owner's approval.
To report a vulnerability, see [SECURITY.md](SECURITY.md).

## Test coverage

The lines a pull request adds to `device/` must be at least 80% covered by tests (the viewer and the
hardware and case generators have no unit tests). The Coverage check's summary lists each changed file:
☀️ 90% or more, 👍 80–89%, 👎 below 80%. To check before pushing, run the commands at the top of
[scripts/new_code_coverage.py](scripts/new_code_coverage.py).

## Making a change

1. Fork the repository and create a branch named after the change:
   `fix/uplink-timeout`, `feat/sms-fallback`.
2. Clone [fleet-stream](https://github.com/Jason-Omondi/fleet-stream) next to this repository. The contract
   test reads its golden ping, and the end-to-end check runs its services.
3. Before opening a pull request, run:

   ```sh
   python3 -m unittest discover -s device     # Windows: py
   scripts/e2e.sh                             # with fleet-stream's Docker stack running
   ```

4. Open the pull request against `develop` and fill in the template.

## Code

- The device and viewer use only the Python standard library and the vendored three.js. Keep it that way, so
  the tracker runs anywhere Python 3.14 does.
- `device/firmware.py` is the firmware logic and knows nothing about HTTP. Transports live in
  `device/uplink.py` and report back through `firmware.Retry` and `firmware.Rejected`.
- The ping format belongs to fleet-stream. Change it there first (golden file and ingest rules), then here.
- The board and case are generated from Python. Edit the generators in `hardware/tools` and `enclosure`,
  not the generated files.
- Comments say why, briefly. Names and tests say what. New behaviour comes with tests.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/): `feat: …`, `fix: …`, `docs: …`,
`refactor: …`, `test: …`, `ci: …`, `chore: …`.
