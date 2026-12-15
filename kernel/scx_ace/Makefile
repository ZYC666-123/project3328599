# SPDX-License-Identifier: Apache-2.0
SCX_SRC ?= $(HOME)/src/scx-v1.0.10
PREFIX ?= /usr/local
.PHONY: all install
.DELETE_ON_ERROR:
all: scx_ace

scx_ace: scx_ace.c scx_ace.bpf.c build.sh Makefile
	bash build.sh "$(SCX_SRC)"

install: scx_ace
	install -D -m 0755 scx_ace "$(DESTDIR)$(PREFIX)/bin/scx_ace"
