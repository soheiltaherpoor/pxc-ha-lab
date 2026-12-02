# Security policy

This repository is a lab: a throwaway database cluster for practising failures on your own machine. Every password in it is a documented default for that purpose, and the compose file publishes ports on your machine only. It is not a hardened production template.

If you find a vulnerability in the scripts or the health checker, or a configuration here that would put a real cluster at risk if used as shown, please report it privately through GitHub's "Report a vulnerability" button on the Security tab rather than in a public issue.

Before adapting this for anything real:

- override every default password (`PXC_ROOT_PASSWORD`, `PXC_XTRABACKUP_PASSWORD`, `LAB_APP_PASSWORD`, `LAB_CHECK_PASSWORD`) and keep the values out of git;
- turn on TLS for client connections and for Galera replication traffic; the lab runs both unencrypted on a private Docker network;
- restrict who can reach the HAProxy ports and the stats page;
- read `docs/decisions/` for what is deliberately simplified.
