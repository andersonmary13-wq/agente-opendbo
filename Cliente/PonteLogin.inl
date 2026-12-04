#ifdef RO_MODULE_ENABLED
#include "PonteEntrada.inl"
#include "PonteLoopback.inl"
extern char g_szAutoLoginID[256];
extern char g_szAutoLoginPass[256];

namespace dbo_agente_login
{
void ClearArguments()
{
    SecureZeroMemory(g_szAutoLoginID, sizeof(g_szAutoLoginID));
    SecureZeroMemory(g_szAutoLoginPass, sizeof(g_szAutoLoginPass));
    SetEnvironmentVariableW(L"AGENTE_DBO_TEST_USER", nullptr);
    SetEnvironmentVariableW(L"AGENTE_DBO_TEST_PASS", nullptr);
}

bool ReadCredential(const WCHAR* variable, const char* fallback, WCHAR* output, DWORD capacity)
{
    const auto count = GetEnvironmentVariableW(variable, output, capacity);
    if (count)
        return count < capacity;
    if (!fallback || !*fallback)
        return false;
    return MultiByteToWideChar(CP_ACP, MB_ERR_INVALID_CHARS, fallback, -1, output, capacity) > 0;
}

void Diagnostic(CLogInGui& gui, bool focus, bool connection, bool loopback, bool credentials, const char* detail)
{
    static std::uint64_t next = 0;
    const auto now = GetTickCount64();
    if (now < next && strcmp(detail, "submitted") != 0)
        return;
    next = now + 400;
    using dbo_agente_entrada::Flag;
    char data[512] = {};
    sprintf_s(data, "{\"stage\":\"login\",\"pid\":%lu,\"focused\":%s,\"visible\":%s,\"ready\":%s,"
        "\"connected\":%s,\"peer_loopback\":%s,\"credentials_present\":%s,\"detail\":\"%s\"}\n", GetCurrentProcessId(),
        Flag(focus), Flag(gui.IsShow() != 0), Flag(gui.RoCanSubmit()), Flag(connection), Flag(loopback), Flag(credentials), detail);
    dbo_agente_entrada::Publish(L"entrada.json", data);
}

void Tick(CLogInGui& gui)
{
    static bool attempted = false;
    if (attempted || !dbo_agente_entrada::IsOptedIn())
        return;

    auto* app = CNtlApplication::GetInstance();
    const bool focus = app && GetForegroundWindow() == app->GetHWnd();
    auto* global = GetDboGlobal();
    const auto& authentication = global->GetConnectData()->sAuthCon;
    const bool connected = authentication.byConnState == SConnectAtomic::SOCKET_STATE_CONNECT;
    const bool loopback = connected && dbo_agente_net::HasLoopbackPeer(authentication.hSocket);
    const bool credentials = (GetEnvironmentVariableW(L"AGENTE_DBO_TEST_USER", nullptr, 0) || *g_szAutoLoginID) &&
        (GetEnvironmentVariableW(L"AGENTE_DBO_TEST_PASS", nullptr, 0) || *g_szAutoLoginPass);
    if (!focus || !gui.IsShow() || !gui.RoCanSubmit() || !connected || !loopback || !credentials)
    {
        const auto* reason = !focus ? "waiting_for_focus" : !gui.IsShow() ? "waiting_for_native_login_gui" :
            !gui.RoCanSubmit() ? "waiting_for_login" : !connected ? "waiting_for_auth_connection" :
            !loopback ? "non_loopback_peer" : "no_credentials";
        Diagnostic(gui, focus, connected, loopback, credentials, reason);
        return;
    }

    attempted = true;
    WCHAR user[NTL_MAX_SIZE_USERID + 1] = {};
    WCHAR password[NTL_MAX_SIZE_USERPW + 1] = {};
    const bool gotUser = ReadCredential(L"AGENTE_DBO_TEST_USER", g_szAutoLoginID, user, _countof(user));
    const bool gotPassword = ReadCredential(L"AGENTE_DBO_TEST_PASS", g_szAutoLoginPass, password, _countof(password));
    ClearArguments();
    const bool submitted = gotUser && gotPassword && gui.RoSubmitCredentials(user, password);
    Diagnostic(gui, focus, connected, loopback, credentials, submitted ? "submitted" : "native_login_refused");

    SecureZeroMemory(user, sizeof(user));
    SecureZeroMemory(password, sizeof(password));
}
} // namespace dbo_agente_login
#endif
