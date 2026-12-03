/* Exercise the actual patched upstream output functions with synthetic words.
 * Include the source because these functions are private to the decoder.
 * Unused demodulation functions are removed by the linker. */
#include "demod_flex.c"
#include <stdarg.h>

int json_mode = 1;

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
    static struct Flex flex;
    flex.Sync.baud = 1600;
    flex.Sync.levels = 2;
    flex.FIW.cycleno = 1;
    flex.FIW.frameno = 23;
    flex.Decode.capcode = 2029568;
    flex.GroupHandler.GroupCodes[0][CAPCODES_INDEX] = 2;
    flex.GroupHandler.GroupCodes[0][1] = 1234567;
    flex.GroupHandler.GroupCodes[0][2] = 7654321;

    unsigned int alpha[] = {1u << 10, 'A' | ('\n' << 7) | ('B' << 14)};
    parse_alphanumeric(&flex, alpha, 'A', 0, 1, 1);

    unsigned int unknown[] = {0x12345678u, 0xabcdef01u};
    flex.Decode.capcode = 1234567;
    parse_unknown(&flex, unknown, 'B', 0, 1);
    return 0;
}
