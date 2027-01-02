CC ?= gcc
CFLAGS := -O2 -U_FORTIFY_SOURCE -D_FORTIFY_SOURCE=2 -march=nehalem -mtune=broadwell -mmovbe -mno-avx -mno-avx2 -mno-bmi -mno-bmi2 -mno-fma -Wall -Wextra -Werror -pthread
BUILD_DIR := build
BIN_DIR := $(BUILD_DIR)/bin
DIST_DIR := dist

.PHONY: all build test package clean check-isa

all: build

$(BIN_DIR):
	mkdir -p $(BIN_DIR)

$(BIN_DIR)/5s-fb-splash: src/init/5s_fb_splash.c | $(BIN_DIR)
	$(CC) $(CFLAGS) $< -o $@

$(BIN_DIR)/5s-init: src/init/5s_init.c | $(BIN_DIR)
	$(CC) $(CFLAGS) $< -o $@

build: $(BIN_DIR)/5s-fb-splash $(BIN_DIR)/5s-init
	mkdir -p $(BUILD_DIR)/config $(BUILD_DIR)/ext
	cp src/proxy/cache_proxy.py $(BIN_DIR)/cache_proxy.py
	cp src/proxy/injected_ui.js $(BIN_DIR)/injected_ui.js
	cp src/disc/disc_manager.py $(BIN_DIR)/disc_manager.py
	cp src/disc/5s-optical-init.sh $(BIN_DIR)/5s-optical-init.sh
	cp src/net/5s-net-fast.sh $(BIN_DIR)/5s-net-fast.sh
	cp src/checkpoint/5s-checkpoint.sh $(BIN_DIR)/5s-checkpoint.sh
	cp src/checkpoint/5s-browser-launch.sh $(BIN_DIR)/5s-browser-launch.sh
	cp src/config/zram-setup.sh $(BIN_DIR)/zram-setup.sh
	cp src/config/5s-audio-init.sh $(BIN_DIR)/5s-audio-init.sh
	cp src/config/5s-bluetooth-init.sh $(BIN_DIR)/5s-bluetooth-init.sh
	cp src/config/5s-usb-log.sh $(BIN_DIR)/5s-usb-log.sh
	cp src/config/grub-5s.cfg $(BUILD_DIR)/config/grub-5s.cfg
	cp src/config/asound-5s.conf $(BUILD_DIR)/config/asound-5s.conf
	cp src/config/chromium-policy.json $(BUILD_DIR)/config/chromium-policy.json
	cp src/ext/* $(BUILD_DIR)/ext/
	chmod +x $(BIN_DIR)/5s-fb-splash $(BIN_DIR)/5s-init \
		$(BIN_DIR)/cache_proxy.py $(BIN_DIR)/disc_manager.py \
		$(BIN_DIR)/5s-optical-init.sh $(BIN_DIR)/5s-net-fast.sh \
		$(BIN_DIR)/5s-checkpoint.sh $(BIN_DIR)/5s-browser-launch.sh \
		$(BIN_DIR)/zram-setup.sh $(BIN_DIR)/5s-audio-init.sh \
		$(BIN_DIR)/5s-bluetooth-init.sh $(BIN_DIR)/5s-usb-log.sh

check-isa: $(BIN_DIR)/5s-fb-splash $(BIN_DIR)/5s-init
	@for bin in $(BIN_DIR)/5s-fb-splash $(BIN_DIR)/5s-init; do \
		if objdump -d "$$bin" | grep -qE '\b(vmov|vadd|vpadd|vpxor|vzeroupper|shrx|shlx|sarx|rorx|andn|blsr|tzcnt|lzcnt)\b'; then \
			echo "ERROR: Forbidden AVX/AVX2/BMI instruction found in $$bin"; \
			exit 1; \
		fi; \
		if objdump -T "$$bin" | grep -qE 'GLIBC_2\.(3[7-9]|[4-9][0-9])'; then \
			echo "ERROR: Binary $$bin requires glibc > 2.36 (incompatible with Debian 12 Bookworm)"; \
			objdump -T "$$bin" | grep -E 'GLIBC_2\.(3[7-9]|[4-9][0-9])'; \
			exit 1; \
		fi; \
	done
	@echo "[PASS] Pentium 3825U ISA & Debian 12 glibc ABI check passed"

test: build check-isa
	bash tests/run_all.sh

package: build check-isa
	bash scripts/build_release.sh

clean:
	rm -rf $(BUILD_DIR) $(DIST_DIR)
