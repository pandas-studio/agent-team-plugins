# Security

## Report a problem

Please do not open a public issue. Use
[the private report form](https://github.com/pandas-studio/agent-team-plugins/security/advisories/new)
on GitHub, which only the maintainers can read. Say which plugin and version you
used, what you did, and what an attacker could gain. Remove secrets and private
code from any transcript you attach.

This is a small project with no fixed response time.

## Supported versions

Only the latest version of each plugin on `main` gets fixes. See
[how to update](./README.md#update-and-remove).

## What the plugins do and do not protect

The plugins start coding CLIs on your machine, with your own logins and
permissions. These points are known, so they need no private report:

- A reviewer is told not to edit files, but the plugin does not enforce it
  ([#265](https://github.com/pandas-studio/agent-team-plugins/issues/265)).
- The coding loops in ralph-trio and spec-trio edit and commit code, and run the
  test command you give them.
- The code and text that a model reads go to that model's provider.
- Transcripts are saved in your project and can hold whatever the model read.
- A model can be misled by text in the code, web pages or pull requests it reads.
  Check its findings before you act on them.

A way around a check that the plugins do make is worth a report. Examples are the
safety checks on log folders, the approval step of langgraph-conductor, and a
value that ends up running as a shell command.
