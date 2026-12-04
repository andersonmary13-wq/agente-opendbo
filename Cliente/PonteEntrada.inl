#pragma once
#include <string>

namespace dbo_agente_entrada
{
inline const std::wstring& Directory()
{
    static const std::wstring directory = []
    {
        WCHAR path[32768] = {};
        const auto length = GetModuleFileNameW(nullptr, path, _countof(path));
        if (!length || length >= _countof(path))
            return std::wstring();
        WCHAR* lastSlash = wcsrchr(path, L'\\');
        if (!lastSlash)
            return std::wstring();
        return std::wstring(path, lastSlash + 1) + L"user\\AgenteDBO\\";
    }();
    return directory;
}

inline bool IsOptedIn()
{
    const auto& directory = Directory();
    if (directory.empty())
        return false;
    const auto attributes = GetFileAttributesW((directory + L"habilitado.flag").c_str());
    return attributes != INVALID_FILE_ATTRIBUTES &&
        !(attributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT));
}

inline void Publish(const WCHAR* filename, const std::string& json)
{
    const auto path = Directory() + filename;
    const auto temporary = path + L"." + std::to_wstring(GetCurrentProcessId()) + L".tmp";
    const auto file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE)
        return;
    DWORD bytes = 0;
    const bool written = WriteFile(file, json.data(), static_cast<DWORD>(json.size()), &bytes, nullptr) != 0;
    CloseHandle(file);
    if (written && bytes == json.size())
        MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING);
}

inline const char* Flag(bool value) { return value ? "true" : "false"; }

inline void RecordLoginResponse(const char* kind, unsigned result, unsigned destinations)
{
    if (!IsOptedIn())
        return;
    char data[256] = {};
    sprintf_s(data, "{\"stage\":\"%s\",\"pid\":%lu,\"result_code\":%u,\"destinations\":%u}\n",
              kind, GetCurrentProcessId(), result, destinations);
    Publish(strcmp(kind, "auth") == 0 ? L"auth-resposta.json" : L"lobby-resposta.json", data);
}
}
