#pragma once
#include <string>
#include <string_view>

namespace marketlab {
inline std::string json_quote(std::string_view value) {
    static constexpr char hex[] = "0123456789abcdef";
    std::string output = "\"";
    for (unsigned char ch : value) {
        if (ch == '"' || ch == '\\') { output += '\\'; output += static_cast<char>(ch); }
        else if (ch < 0x20) { output += "\\u00"; output += hex[ch >> 4]; output += hex[ch & 15]; }
        else output += static_cast<char>(ch);
    }
    return output + '"';
}
}
