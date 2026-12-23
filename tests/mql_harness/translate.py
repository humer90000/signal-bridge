# hacky mq5 -> c++ so we can run the EA in tests
import re
import sys


def translate(source: str) -> str:
    source = re.sub(r"^#property.*$", "", source, flags=re.MULTILINE)
    source = re.sub(r"^input\s+", "", source, flags=re.MULTILINE)
    source = re.sub(r"\b(string|char|long|Entry)\s+(\w+)\[\];", r"std::vector<\1> \2;", source)
    return source


if __name__ == "__main__":
    ea, out = sys.argv[1], sys.argv[2]
    with open(ea, encoding="utf-8") as handle:
        code = translate(handle.read())
    with open(out, "w", encoding="utf-8") as handle:
        handle.write('#include "mt5_mock.hpp"\n' + code + '\n#include "driver.hpp"\n')
