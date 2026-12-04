#ifdef RO_MODULE_ENABLED
#include "ChannelSelectGui.h"
#include "LobbyManager.h"
#include "NtlApplication.h"
#include "PonteEntrada.inl"
#include "PonteLoopback.inl"
#include "RoModule/RoClientBridge.h"
#include <sstream>

namespace dbo_agente_lobby
{
void AppendName(std::ostream& out, const WCHAR* name)
{
    char utf8[NTL_MAX_SIZE_CHAR_NAME * 4 + 1] = {};
    const auto size = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, name, -1, utf8, sizeof(utf8), nullptr, nullptr);
    out << '"';
    for (int index = 0; index + 1 < size; ++index)
    {
        const auto ch = static_cast<unsigned char>(utf8[index]);
        if (ch == '"' || ch == '\\')
            out << '\\';
        if (ch >= 0x20)
            out << static_cast<char>(ch);
    }
    out << '"';
}

void Diagnostic(CLobby* lobby, bool focus, bool connected, bool loopback, const char* detail,
                unsigned selected = 0, unsigned channel = 255)
{
    static std::uint64_t next = 0;
    const auto now = GetTickCount64();
    if (now < next && selected == 0)
        return;
    next = now + 400;
    using dbo_agente_entrada::Flag;
    std::ostringstream out;
    out << "{\"stage\":\"lobby\",\"pid\":" << GetCurrentProcessId() << ",\"focused\":" << Flag(focus)
        << ",\"connected\":" << Flag(connected) << ",\"peer_loopback\":" << Flag(loopback)
        << ",\"detail\":\"" << detail << "\",\"selected_character\":" << selected << ",\"channel\":" << channel
        << ",\"characters\":[";
    bool comma = false;
    for (BYTE index = 0; lobby && index < lobby->GetCharacterCount() && index < NTL_MAX_COUNT_USER_CHAR_SLOT; ++index)
    {
        const auto* row = lobby->GetCharacter(index);
        if (!row)
            continue;
        if (comma)
            out << ',';
        comma = true;
        out << "{\"id\":" << row->tSummary.charId << ",\"name\":";
        AppendName(out, row->tSummary.awchName);
        out << '}';
    }
    out << "]}\n";
    dbo_agente_entrada::Publish(L"lobby.json", out.str());
}

void Tick(CCharSelectGui* gui)
{
    static bool attempted = false;
    if (attempted || !dbo_agente_entrada::IsOptedIn())
        return;

    auto* app = CNtlApplication::GetInstance();
    const auto& connection = GetDboGlobal()->GetConnectData()->sCharCon;
    const bool focus = app && GetForegroundWindow() == app->GetHWnd();
    const bool connected = connection.byConnState == SConnectAtomic::SOCKET_STATE_CONNECT;
    const bool loopback = connected && dbo_agente_net::HasLoopbackPeer(connection.hSocket);
    if (!loopback)
    {
        Diagnostic(nullptr, focus, connected, loopback, "waiting_for_local_lobby");
        return;
    }

    auto* manager = GetLobbyManager();
    auto* lobby = manager ? manager->GetLobby(manager->GetSelectedServerHandle()) : nullptr;
    if (!focus || !gui || !gui->IsShow() || !lobby || manager->IsWaitingChannelInfo() || !lobby->GetCharacterCount())
    {
        Diagnostic(lobby, focus, connected, loopback, !focus ? "waiting_for_focus" :
            !gui || !gui->IsShow() ? "waiting_for_native_character_gui" : "waiting_for_roster_or_channel");
        return;
    }

    WCHAR name[NTL_MAX_SIZE_CHAR_NAME + 1] = {};
    const auto length = GetEnvironmentVariableW(L"AGENTE_DBO_TEST_CHAR", name, _countof(name));
    if (!length)
    {
        Diagnostic(lobby, focus, connected, loopback, "no_test_character_requested");
        return;
    }

    if (length >= _countof(name))
    {
        attempted = true;
        SetEnvironmentVariableW(L"AGENTE_DBO_TEST_CHAR", nullptr);
        Diagnostic(lobby, focus, connected, loopback, "test_character_name_too_long");
        return;
    }

    auto* channelUi = gui->RoChannelSelector();
    if (!channelUi || channelUi->IsShow())
    {
        Diagnostic(lobby, focus, connected, loopback, "waiting_for_channel_gui");
        return;
    }
    for (BYTE n = 0; n < lobby->GetCharacterCount() && n < NTL_MAX_COUNT_USER_CHAR_SLOT; ++n)
    {
        const auto* character = lobby->GetCharacter(n);
        if (!character || wcsncmp(character->tSummary.awchName, name, _countof(name)) != 0)
            continue;
        if (character->bReservatedDelete || character->tSummary.bNeedNameChange ||
            !roclient::CanEnterNativeLobbyCharacter(character->tSummary.charId, !character->tSummary.bTutorialFlag))
        {
            Diagnostic(lobby, focus, connected, loopback, "native_character_not_ready");
            return;
        }

        const auto characterId = character->tSummary.charId;
        for (BYTE index = 0; index < lobby->GetChannelCount() && index < NTL_MAX_SERVER_CHANNEL_COUNT_IN_SERVER_FARM; ++index)
        {
            const auto* channel = lobby->GetChannel(index);
            if (!channel || !channel->bIsVisible || channel->byServerChannelIndex == DOJO_CHANNEL_INDEX ||
                (channel->byServerStatus != DBO_SERVER_STATUS_UP && channel->byServerStatus != DBO_SERVER_STATUS_OPEN) ||
                (channel->dwMaxLoad && channel->dwLoad >= channel->dwMaxLoad))
                continue;
            attempted = true;
            SetEnvironmentVariableW(L"AGENTE_DBO_TEST_CHAR", nullptr);
            const bool submitted = gui->RoChooseCharacter(characterId) &&
                lobby->GetSelectedCharacterIndex() == n && gui->RoBeginEnter() && channelUi->RoChooseChannel(index);
            Diagnostic(lobby, focus, connected, loopback, submitted ? "selected" : "native_lobby_refused", characterId, index);
            return;
        }
        Diagnostic(lobby, focus, connected, loopback, "no_open_ordinary_channel");
        return;
    }
    Diagnostic(lobby, focus, connected, loopback, "test_character_not_in_roster");
}
}
#endif
