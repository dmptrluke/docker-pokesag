/* Exercise upstream's actual ALN group formatter, including pipe-bearing text. */
#include "demod_flex_next.c"
#include <stdarg.h>

void _verbprintf(int level, const char *format, ...)
{
    if (level != 0) return;
    va_list args;
    va_start(args, format);
    vprintf(format, args);
    va_end(args);
}

int main(void)
{
    static struct Flex_Next flex;
    flex.GroupHandler.GroupCodes[0][CAPCODES_INDEX] = 2;
    flex.GroupHandler.GroupCodes[0][1] = 1234567;
    flex.GroupHandler.GroupCodes[0][2] = 7654321;
    unsigned int alpha[] = {'A' | ('|' << 7) | ('%' << 14)};
    printf("FLEX_NEXT|1600/2|01.023.A|0002029568|SG|5|ALN|");
    parse_alphanumeric(&flex, alpha, 0, 1, 0, 1, 1, 0);
    printf("\n");
    return 0;
}
