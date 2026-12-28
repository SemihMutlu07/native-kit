BLOOD ?= $(HOME)/.local/bin/blood
CARGO ?= $(HOME)/.cargo/bin/cargo
JOBS ?= 2
UNAME := $(shell uname -s)
.PHONY: all check test bench clean phase1 adapters package verify bench-core
all:
	mkdir -p build
	$(BLOOD) build cli.main --release -o build/dormer
	$(BLOOD) build kit.cabi --release --emit cdylib --emit-header build/dormer.h -o build/$(LIB)
check:
	python3 -B tests/source.py
	$(BLOOD) check
	$(BLOOD) lint
phase1: verify
bench: all
phase1 bench:
	BLOOD="$(BLOOD)" python3 -B bench/run.py
# Model-free tasks, payload bytes and latency. Needs no rival browsers.
bench-core: all $(if $(filter Darwin,$(UNAME)),probes)
	python3 -B bench/core.py --save
clean:
	rm -rf build runtime/build

RUSTC ?= $(HOME)/.cargo/bin/rustc
NODE_INCLUDE ?= $(shell node -p 'require("path").resolve(process.execPath,"../../include/node")')
package: adapters
	BLOOD="$(BLOOD)" GPU="$(GPU)" python3 -B sdk/package.py
verify: test package

ifeq ($(UNAME),Darwin)
ifeq ($(GPU),1)
SCENE_FEATURES = --features scene-runtime/vello
endif
export MACOSX_DEPLOYMENT_TARGET = 14.0
LIB = libdormer.dylib
LINK = -Ibuild -Lbuild -ldormer -Wl,-rpath,@loader_path
.PHONY: kernel test-scene
all: kernel
kernel:
	RUSTFLAGS="$(RUSTFLAGS) --remap-path-prefix=$(HOME)=/build" $(CARGO) build --manifest-path engine/Cargo.toml --release --locked -p scene-ffi $(SCENE_FEATURES) -j$(JOBS)
	# Leave Cargo's archive intact. Exclude local symbols and debug paths from the host.
	mkdir -p runtime/build
	xcrun strip -S -x -o runtime/build/libdormer_scene.a engine/target/release/libdormer_scene.a
package: worker
.PHONY: worker test-worker
worker:
	RUSTFLAGS="$(RUSTFLAGS) --remap-path-prefix=$(HOME)=/build" $(CARGO) build --manifest-path engine/Cargo.toml --release --locked -p scene-runtime --features worker --bin dormer-worker -j$(JOBS)
	mkdir -p build
	xcrun strip -S -x -o build/dormer-worker engine/target/release/dormer-worker
test-worker: all worker
	python3 -B tests/worker.py
	python3 -B tests/debug.py
	python3 -B tests/network.py
	python3 -B tests/recording.py
test-scene: adapters check test-worker
	$(CARGO) test --manifest-path engine/Cargo.toml --locked --workspace -j$(JOBS)
	BLOOD_NO_VERDICT_CACHE=1 $(BLOOD) test --release --all-reaching
	build/abi
	build/scene_view
# The Blood half of the Linux build has to compile from a Mac too. Its C half needs Linux headers.
.PHONY: check-linux
check: check-linux
check-linux:
	mkdir -p build
	$(BLOOD) build cli.main --release --emit ir --target x86_64-unknown-linux-gnu -o build/linux-ir
test-check: all
	python3 -B tests/check.py
	python3 -B tests/minimize.py
	python3 -B tests/observations.py
	python3 -B tests/compare.py
	python3 -B tests/identity.py
	python3 -B tests/actions.py
	python3 -B tests/words.py
	python3 -B tests/run.py
	python3 -B tests/repair.py
	python3 -B tests/textclient.py
	python3 -B tests/sessions.py
test-audio: all
	python3 -B tests/audio.py
# What watches a session from outside, and what tells a test from inside it which window is key.
probes:
	mkdir -p build
	clang -fobjc-arc -Wall -Wextra -Werror tests/background.m -framework AppKit -framework CoreGraphics -o build/background
	clang -fobjc-arc -Wall -Wextra -Werror -dynamiclib tests/quiet.m -framework AppKit -o build/quiet.dylib
test-quiet: all probes
	python3 -B tests/pages.py
	python3 -B tests/quiet.py
test: test-scene test-check test-audio test-quiet
	python3 tests/integration.py
# Opt-in renderer verification. Default build stays independent of wgpu.
.PHONY: test-metal test-react test-wpt test-leaks test-check test-audio test-quiet probes
test-metal:
	$(MAKE) GPU=1 adapters
	$(CARGO) test --manifest-path engine/Cargo.toml --locked -p scene-gpu --features vello -j$(JOBS)
	DORMER_SCENE_RENDERER=vello build/scene_view
	DORMER_SCENE_RENDERER=vello python3 -B bench/layout.py
	DORMER_SCENE_RENDERER=vello python3 -B bench/scene.py --media "$${DORMER_RENDER_DIR:-$${TMPDIR:-/tmp}}"
test-react: all
	bun tests/react.mjs "$(REACT_ROOT)" $(if $(HEXI),--hexi) $(if $(COMPARE),--compare)
test-wpt: all
	python3 -B bench/wpt.py "$(WPT_ROOT)"
test-leaks: adapters
	leaks --atExit -- build/abi
	python3 -B tests/leaks.py
adapters: all
	clang -fobjc-arc -Wall -Wextra -Werror tests/scene_view.m $(LINK) -framework AppKit -framework QuartzCore -framework IOSurface -o build/scene_view
	clang -Wall -Wextra -Werror tests/abi.c $(LINK) -o build/abi
	clang -Wall -Wextra -Werror -bundle -undefined dynamic_lookup -I$(NODE_INCLUDE) examples/node.c $(LINK) -o build/dormer.node
	cp sdk/node/index.mjs build/index.mjs
	$(RUSTC) --edition 2021 -Dwarnings examples/embed.rs -L build -C link-arg=-Wl,-rpath,@loader_path -o build/embed
else
# Linux links no Scene kernel: registry.entries() leaves the Scene tools out there.
LIB = libdormer.so
# Let pkg-config select the distro's multiarch include paths for Blood's C compiler.
LINUX_DEPS = webkit2gtk-4.1 libavformat libavcodec libavutil libswscale libswresample
linux-includes := $(shell pkg-config --cflags-only-I $(LINUX_DEPS))
# Blood does not pass CPATH or CFLAGS on to clang, so give it a clang that adds the
# distro include paths itself. Set BLOOD_CC to use a different compiler.
LINUX_CC := $(CURDIR)/build/linux-cc
ifeq ($(origin BLOOD_CC),undefined)
export BLOOD_CC := $(LINUX_CC)
endif
.PHONY: linux-deps
linux-deps:
	pkg-config --print-errors --exists $(LINUX_DEPS)
	mkdir -p build
	printf '#!/bin/sh\nexec clang %s "$$@"\n' '$(linux-includes)' > $(LINUX_CC)
	chmod +x $(LINUX_CC)
all: linux-deps
LINK = -Ibuild -Lbuild -ldormer -Wl,-rpath,'$$ORIGIN'
test: adapters check
	BLOOD_NO_VERDICT_CACHE=1 $(BLOOD) test --release --all-reaching
	python3 tests/integration.py
	python3 -B tests/textclient.py
adapters: all
	clang -Wall -Wextra -Werror tests/abi.c $(LINK) -o build/abi
	clang -Wall -Wextra -Werror -shared -fPIC -I$(NODE_INCLUDE) examples/node.c $(LINK) -o build/dormer.node
	cp sdk/node/index.mjs build/index.mjs
	$(RUSTC) --edition 2021 -Dwarnings examples/embed.rs -L build -C 'link-arg=-Wl,-rpath,$$ORIGIN' -o build/embed
	cp tests/background.py build/background
	chmod +x build/background
endif
