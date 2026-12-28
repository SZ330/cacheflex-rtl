/*
 * cf-tools: static multi-call binary of the Linux user programs (see sw/linux/Makefile).
 * Dispatches on the basename of argv[0] (/usr/bin/<program> symlinks), or on argv[1]
 * when invoked as "cf-tools <program> [args]".
 */
#include <stdio.h>
#include <string.h>

#define TOOL(n) int cf_tool_##n(int argc, char **argv);
#include "cf_tools_table.h"
#undef TOOL

static const struct {
	const char *name;
	int (*fn)(int, char **);
} tools[] = {
#define TOOL(n) { #n, cf_tool_##n },
#include "cf_tools_table.h"
#undef TOOL
};

int main(int argc, char **argv)
{
	const char *b = argc > 0 ? strrchr(argv[0], '/') : NULL;
	size_t i;

	b = b ? b + 1 : (argc > 0 ? argv[0] : "");
	if (!strcmp(b, "cf-tools") && argc > 1) {
		argc--;
		argv++;
		b = argv[0];
	}
	for (i = 0; i < sizeof(tools) / sizeof(tools[0]); i++)
		if (!strcmp(b, tools[i].name))
			return tools[i].fn(argc, argv);
	fprintf(stderr, "cf-tools: unknown program '%s'; available:", b);
	for (i = 0; i < sizeof(tools) / sizeof(tools[0]); i++)
		fprintf(stderr, " %s", tools[i].name);
	fputc('\n', stderr);
	return 127;
}
