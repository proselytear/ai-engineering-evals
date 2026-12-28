DC = docker compose
CASES = eval-platform eval-project eval-regression
.PHONY: evals $(CASES) eval-test build
evals: $(CASES)
$(CASES) eval-test:
	$(DC) run --rm $@
build:
	$(DC) --profile evals build
