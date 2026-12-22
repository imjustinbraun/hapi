CC ?= gcc
AARCH64_CC ?= aarch64-linux-gcc
CFLAGS = -std=c99 -O2 -Wall -Wextra -D_POSIX_C_SOURCE=200809L -Iinclude
LDFLAGS = -lm -lz

LIB_SRCS = src/mfd_fb.c src/mfd_font.c src/mfd_font_data.c src/mfd_json.c src/mfd_ws.c src/mfd_render.c src/mfd_video.c src/mfd_hal.c

.PHONY: all native aarch64 test clean

all: native

src/mfd_font_data.c: tools/gen_font.py
	python3 tools/gen_font.py

native: mfd-client test_render

mfd-client: $(LIB_SRCS) src/main.c
	$(CC) $(CFLAGS) -o $@ $(LIB_SRCS) src/main.c $(LDFLAGS)

test_render: $(LIB_SRCS) tests/test_render.c
	$(CC) $(CFLAGS) -o $@ $(LIB_SRCS) tests/test_render.c $(LDFLAGS)

aarch64: mfd-client-aarch64

mfd-client-aarch64: $(LIB_SRCS) src/main.c
	$(AARCH64_CC) $(CFLAGS) -o $@ $(LIB_SRCS) src/main.c $(LDFLAGS)

test: test_render
	./test_render /tmp/mfd-test-a1.ppm

clean:
	rm -f mfd-client mfd-client-aarch64 test_render
