# web-UAT-companion
A web based companion to conduct UAT using excel based test cases. It aims to automate the testing. However, it asks for human intervention where needed. 

## Install as a Claude Code plugin

```
/plugin marketplace add accessmandy1986/web-UAT-companion
/plugin install web-uat-companion@web-uat-companion
```

## Update from an earlier version

Anyone who installed the plugin before must update it to get the latest changes. In a terminal:

```bash
claude plugin marketplace update web-uat-companion
claude plugin update web-uat-companion@web-uat-companion
```

Then restart Claude Code. The current version number is in
[plugin.json](web-uat-companion/.claude-plugin/plugin.json).

## Before you file Jira tickets

The Jira values in this repository are **placeholders**. Each team must enter its own site, project key, epic and field
IDs in its local `config/uat.config.json` first: see
[Jira setup](web-uat-companion/README.md#jira-setup-each-team).

## More information

See [web-uat-companion/README.md](web-uat-companion/README.md) for workspace setup and usage. Credentials, test cards,
run results and defect drafts stay in a local workspace (`*.local.json`, `runs/`, `defects/`) and are never committed.
