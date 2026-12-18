# Security Policy

## Supported versions

Security fixes are applied to the latest stable release. Older releases may
be assessed when an affected deployment cannot upgrade immediately, but they do
not receive routine fixes.

An RC does not replace the stable release for security maintenance. Report
suspected defects in an RC through the same private channel. If a report
affects a candidate, hold promotion until the impact is assessed.

For an affected dependency, identify the image digest, software bill of
materials, pinned source revision and any project patch. Apply the fix in
a reviewed build. Repeat validation, qualification and
[rollback checks](docs/operations.md#upgrade-and-rollback) before release.
Do not update packages inside a running IOC. See the
[support and maintenance contract](docs/maintenance.md).

## Reporting a vulnerability

Use GitHub's private vulnerability reporting through
[Report a vulnerability](https://github.com/fermi-ad/redis-pvxs-ioc/security/advisories/new).
Do not open a public issue for suspected vulnerabilities and do not include live
credentials, private configuration, or production data in a report.

Include the affected version/revision, deployment shape, reproduction conditions,
and potential impact. Maintainers will acknowledge the report, coordinate a fix
and disclosure timeline, and publish a security advisory when appropriate.
