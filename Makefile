PYTHON ?= python3
DRILL ?= node-loss

.PHONY: help test lint up down status recover backup drill drills haproxy-check logs

help:
	@echo "test           unit tests and repository invariants (no Docker needed)"
	@echo "lint           validate compose, HAProxy config and shell scripts (needs Docker, shellcheck)"
	@echo "up             build and start the cluster behind HAProxy"
	@echo "down           stop everything and delete the data volumes"
	@echo "status         cluster size and state as each node sees it"
	@echo "drill          run one failure drill: make drill DRILL=node-loss|partition|full-crash|backup-restore"
	@echo "drills         run all drills one after another"
	@echo "recover        bring the cluster back after all nodes went down"
	@echo "backup         logical dump of labdb into ./backups"

test:
	$(PYTHON) -m unittest discover -s tests -v

haproxy-check:
	docker run --rm \
		--add-host pxc1:127.0.0.1 --add-host pxc2:127.0.0.1 --add-host pxc3:127.0.0.1 --add-host checker:127.0.0.1 \
		-v "$(CURDIR)/haproxy/haproxy.cfg:/usr/local/etc/haproxy/haproxy.cfg:ro" \
		haproxy:3.0 haproxy -c -f /usr/local/etc/haproxy/haproxy.cfg

lint: haproxy-check
	docker compose config -q
	docker compose -f compose.yaml -f compose.bootstrap.yaml config -q
	shellcheck -x -P SCRIPTDIR scripts/*.sh tests/drills.sh

up:
	bash -c 'source scripts/lib.sh && lab_up'

down:
	bash -c 'source scripts/lib.sh && lab_down'

status:
	@for n in pxc1 pxc2 pxc3; do \
		printf '%s: ' $$n; \
		docker compose exec -T -e MYSQL_PWD=$${PXC_ROOT_PASSWORD:-lab-root-password} $$n \
			mysql -uroot -N -B -e "SELECT CONCAT(VARIABLE_VALUE) FROM performance_schema.global_status WHERE VARIABLE_NAME IN ('wsrep_local_state_comment','wsrep_cluster_status','wsrep_cluster_size')" \
			| paste -sd' ' - || echo "not running"; \
	done

recover:
	bash scripts/recover.sh

backup:
	bash scripts/backup.sh

drill:
	bash tests/drills.sh $(DRILL)

drills:
	bash tests/drills.sh all
