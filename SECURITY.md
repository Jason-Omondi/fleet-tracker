# Security policy

## Reporting a vulnerability

Please don't open a public issue. Report it privately from the
[Security tab](https://github.com/Jason-Omondi/fleet-tracker/security/advisories/new) with
**Report a vulnerability**. Include what an attacker can do, and the steps or a request that shows it.
The code owner replies in the advisory, and you're credited there once it's fixed.

Fixes are released on `main`. The ping format and ingest API belong to
[fleet-stream](https://github.com/Jason-Omondi/fleet-stream); report issues in those there.

## Automated checks

Every pull request runs CodeQL, dependency review and a CodeRabbit review, and GitHub scans pushes for
secrets. Dependabot keeps GitHub Actions up to date. The device uses only the Python standard library;
the viewer's three.js is vendored, so Dependabot doesn't see it and it's updated by hand.
