#pragma once
// Minimal shim for the upstream installer code: util::logLine -> tseed_log_cb
#include <string>
extern "C" void tseed_log_cb(const char* s);
namespace util {
inline void logLine(const std::string& s) { tseed_log_cb(s.c_str()); }
}
