FQBN := rp2040:rp2040:waveshare_rp2040_zero
PORT ?= COM4
# arduino-cli 1.x 要求 sketch 目录名与主 .ino 同名，而源码就放在本目录里，
# 所以每次构建先把它需要的文件暂存到 build_sketch/<名字>/，再从那里编译。
SKETCH_NAME := a7c_uart_boot
STAGE_DIR := build_sketch/$(SKETCH_NAME)
BUILD_DIR := build
ONBOARD_BUILD_DIR := build_onboard
ONBOARD_DEFINES := -DOPEN_DRAIN -DONBOARD
DEFINES ?=
CORE_URL := https://github.com/earlephilhower/arduino-pico/releases/download/global/package_rp2040_index.json

ARDUINO_CLI  := arduino-cli
ARDUINO_DATA := $(strip $(shell $(ARDUINO_CLI) config get directories.data))
PIOASM       := $(firstword $(wildcard \
                  $(ARDUINO_DATA)/packages/rp2040/tools/pqt-pioasm/*/pioasm.exe \
                  $(ARDUINO_DATA)/packages/rp2040/tools/pqt-pioasm/*/pioasm))

.PHONY: all setup stage stage-onboard build flash onboard flash-onboard clean

all: build

setup:
	$(ARDUINO_CLI) core update-index --additional-urls $(CORE_URL)
	$(ARDUINO_CLI) core install rp2040:rp2040 --additional-urls $(CORE_URL)

a7c_serialboot.pio.h: a7c_serialboot.pio
	$(PIOASM) -o c-sdk $< $@

ws2812.pio.h: ws2812.pio
	$(PIOASM) -o c-sdk $< $@

stage: a7c_serialboot.pio.h ws2812.pio.h
	mkdir -p $(STAGE_DIR)
	cp -f $(SKETCH_NAME).ino a7c_serialboot.pio.h ws2812.pio.h $(STAGE_DIR)

build: stage
	$(ARDUINO_CLI) compile --fqbn $(FQBN) --build-path $(BUILD_DIR) \
		--build-property "compiler.cpp.extra_flags=$(DEFINES)" $(STAGE_DIR)
	cp -f $(BUILD_DIR)/$(SKETCH_NAME).ino.uf2 $(BUILD_DIR)/$(SKETCH_NAME)_host.uf2

flash: build
	$(ARDUINO_CLI) upload --fqbn $(FQBN) --port $(PORT) --input-dir $(BUILD_DIR) $(STAGE_DIR)

# Standalone build: no host, the firmware waits for the camera to pull the line
# high and then plays out/payload_w.a3 itself.  Needs the open-drain carrier,
# otherwise the wire is always high and the low baseline never appears.
onboard_blob.h: ../../tools/gen_onboard_blob.py ../../out/payload_w.a3
	python ../../tools/gen_onboard_blob.py

stage-onboard: stage onboard_blob.h
	cp -f onboard_blob.h $(STAGE_DIR)

onboard: stage-onboard
	$(ARDUINO_CLI) compile --fqbn $(FQBN) --build-path $(ONBOARD_BUILD_DIR) \
		--build-property "compiler.cpp.extra_flags=$(ONBOARD_DEFINES)" $(STAGE_DIR)
	cp -f $(ONBOARD_BUILD_DIR)/$(SKETCH_NAME).ino.uf2 $(ONBOARD_BUILD_DIR)/$(SKETCH_NAME)_onboard.uf2

flash-onboard: onboard
	$(ARDUINO_CLI) upload --fqbn $(FQBN) --port $(PORT) --input-dir $(ONBOARD_BUILD_DIR) $(STAGE_DIR)

clean:
	rm -rf $(BUILD_DIR) $(ONBOARD_BUILD_DIR) build_sketch a7c_serialboot.pio.h ws2812.pio.h onboard_blob.h
