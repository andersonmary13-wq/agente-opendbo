// Included by GameStage.cpp. The only external interface is the local game-data directory.
#include "DboGlobal.h"
#include "DboPacketGenerator.h"
#include "DboTSCQAgency.h"
#include "DboTSCQCtrl.h"
#include "DboTSCompleteQInfo.h"
#include "ItemTable.h"
#include "IconMoveManager.h"
#include "MerchantTable.h"
#include "MobTable.h"
#include "MultiDialogGui.h"
#include "NtlTSCont.h"
#include "NpcTable.h"
#include "NPCShop.h"
#include "NtlFSMDef.h"
#include "NtlBuffContainer.h"
#include "NtlInventory.h"
#include "NtlItem.h"
#include "NtlPacketGU.h"
#include "NtlPacketLockManager.h"
#include "NtlSkillContainer.h"
#include "NtlSobBuff.h"
#include "NtlSobBuffAttr.h"
#include "NtlSobGroup.h"
#include "NtlSobItemAttr.h"
#include "NtlSobMonsterAttr.h"
#include "NtlSobNpcAttr.h"
#include "NtlSobIcon.h"
#include "NtlSobSkill.h"
#include "NtlSobSkillAttr.h"
#include "NtlSobWorldItemAttr.h"
#include "QuestProposalGui.h"
#include "QuestRewardGui.h"
#include "SkillTable.h"
#include "SystemEffectTable.h"
#include "TableContainer.h"
#include "TextAllTable.h"
#include "TradeCart.h"
#include "UseItemTable.h"
#include "RoModule/GuiRoQuests.h"
#include "RoModule/RoClientBridge.h"
#include "PonteLoopback.inl"
#include <cstdint>
#include <cmath>
#include <iomanip>
#include <locale>
#include <sstream>
#include <vector>

namespace dbo_agente
{
namespace
{
constexpr auto EnabledFile = L"habilitado.flag";
constexpr auto CommandFile = L"comando.txt";
constexpr auto StateFile = L"estado.json";
constexpr auto CameraFile = L"camera_follow.flag";
constexpr std::uint64_t MaxLeaseMs = 4500;
constexpr float MaxStep = 20.0f;
constexpr float VisibleRange = 65.0f;
constexpr unsigned NoTable = 0xFFFFFFFFu;

std::wstring Directory()
{
    WCHAR executable[32768] = {};
    const DWORD length = GetModuleFileNameW(nullptr, executable, _countof(executable));
    if (!length || length >= _countof(executable))
        return {};

    std::wstring path(executable, length);
    const auto slash = path.find_last_of(L"\\/");
    if (slash == std::wstring::npos)
        return {};

    path.resize(slash + 1);
    return path + L"user\\AgenteDBO\\";
}

std::uint64_t UnixMs()
{
    FILETIME stamp;
    GetSystemTimeAsFileTime(&stamp);
    ULARGE_INTEGER value;
    value.LowPart = stamp.dwLowDateTime;
    value.HighPart = stamp.dwHighDateTime;
    constexpr std::uint64_t FileTimeEpoch = 116444736000000000ULL;
    return (value.QuadPart - FileTimeEpoch) / 10000;
}

bool PlainFile(const std::wstring& name)
{
    const DWORD attributes = GetFileAttributesW(name.c_str());
    return attributes != INVALID_FILE_ATTRIBUTES &&
        !(attributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT));
}

bool Loopback()
{
    auto* global = GetDboGlobal();
    if (!global)
        return false;
    const auto& game = global->GetConnectData()->sGameCon;
    return game.byConnState == SConnectAtomic::SOCKET_STATE_CONNECT &&
        dbo_agente_net::HasLoopbackPeer(game.hSocket);
}

bool Focused()
{
    auto* app = CNtlApplication::GetInstance();
    return app && app->GetHWnd() && GetForegroundWindow() == app->GetHWnd();
}

std::string Utf8(const WCHAR* value)
{
    if (!value || !*value)
        return {};
    const auto length = static_cast<int>(wcslen(value));
    const int bytes = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value, length, nullptr, 0, nullptr, nullptr);
    if (bytes <= 0)
        return {};
    std::string converted(bytes, '\0');
    return WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value, length, &converted[0], bytes, nullptr, nullptr)
        ? converted : std::string();
}

void Quote(std::ostream& out, const std::string& value)
{
    out << '"';
    constexpr char Hex[] = "0123456789abcdef";
    for (const unsigned char ch : value)
    {
        if (ch == '"' || ch == '\\')
            out << '\\' << static_cast<char>(ch);
        else if (ch < 0x20)
            out << "\\u00" << Hex[ch >> 4] << Hex[ch & 15];
        else
            out << static_cast<char>(ch);
    }
    out << '"';
}

void Position(std::ostream& out, const RwV3d& pos)
{
    const auto write = [&out](float value)
    {
        if (std::isfinite(value))
            out << value;
        else
            out << "null";
    };
    out << "\"x\":";
    write(pos.x);
    out << ",\"y\":";
    write(pos.y);
    out << ",\"z\":";
    write(pos.z);
}

float DistanceXZ(const RwV3d& a, const RwV3d& b)
{
    return std::hypot(a.x - b.x, a.z - b.z);
}

bool Publish(const std::wstring& path, const std::string& json)
{
    const auto temporary = path + L"." + std::to_wstring(GetCurrentProcessId()) + L".tmp";
    HANDLE file = CreateFileW(temporary.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE)
        return false;
    DWORD bytes = 0;
    const bool written = WriteFile(file, json.data(), static_cast<DWORD>(json.size()), &bytes, nullptr) != 0;
    CloseHandle(file);
    return written && bytes == json.size() && MoveFileExW(temporary.c_str(), path.c_str(), MOVEFILE_REPLACE_EXISTING);
}

struct Area
{
    float centerX = 0;
    float centerZ = 0;
    float radius = 0;
    unsigned map = NoTable;

    bool Contains(const RwV3d& pos, unsigned mapId) const
    {
        if (!std::isfinite(pos.x) || !std::isfinite(pos.z))
            return false;
        if (map != NoTable && mapId != map)
            return false;
        return radius == 0 || std::hypot(pos.x - centerX, pos.z - centerZ) <= radius;
    }
};

struct Command
{
    std::string session;
    std::uint64_t seq = 0;
    unsigned world = 0;
    unsigned character = 0;
    std::uint64_t expires = 0;
    std::string mode;
    std::vector<std::string> args;
};

template<typename T>
bool Number(const std::string& token, T& value)
{
    std::istringstream in(token);
    in.imbue(std::locale::classic());
    return (in >> value) && in.peek() == std::char_traits<char>::eof();
}

bool Unsigned(const std::string& value)
{
    return !value.empty() && value.find_first_not_of("0123456789") == std::string::npos;
}

bool ReadCommand(const std::wstring& path, Command& cmd)
{
    HANDLE file = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (file == INVALID_HANDLE_VALUE)
        return false;
    char bytes[1024];
    DWORD read = 0;
    const bool ok = ReadFile(file, bytes, sizeof(bytes), &read, nullptr) != 0;
    CloseHandle(file);
    if (!ok || !read || read == sizeof(bytes))
        return false;
    std::string line(bytes, read);
    if (!line.empty() && line.back() == '\n')
        line.pop_back();
    if (!line.empty() && line.back() == '\r')
        line.pop_back();
    if (line.find_first_of("\r\n") != std::string::npos)
        return false;

    std::vector<std::string> parts;
    std::istringstream fields(line);
    std::string part;
    while (std::getline(fields, part, '\t'))
        parts.push_back(part);

    if (parts.size() < 6 || parts.size() > 15 || !Unsigned(parts[1]) || !Unsigned(parts[2]) ||
        !Unsigned(parts[3]) || !Unsigned(parts[4]) || !Number(parts[1], cmd.seq) ||
        !Number(parts[2], cmd.world) || !Number(parts[3], cmd.character) ||
        !Number(parts[4], cmd.expires))
        return false;

    cmd.session = std::move(parts[0]);
    cmd.mode = std::move(parts[5]);
    cmd.args.assign(parts.begin() + 6, parts.end());
    return true;
}

bool ParseArea(const std::vector<std::string>& args, size_t start, Area& area)
{
    if (args.size() == start)
        return true;
    return args.size() == start + 4 && Number(args[start], area.centerX) &&
        Number(args[start + 1], area.centerZ) && Number(args[start + 2], area.radius) &&
        Unsigned(args[start + 3]) && Number(args[start + 3], area.map) &&
        std::isfinite(area.centerX) && std::isfinite(area.centerZ) &&
        std::isfinite(area.radius) && area.radius >= 3 && area.radius <= 500;
}

enum class TradeStatus { None, Pending, Confirmed, Refused, Uncertain };

struct TradeState
{
    TradeStatus status = TradeStatus::None;
    std::string session;
    std::uint64_t seq = 0;
    unsigned character = 0;
    unsigned merchant = 0;
    unsigned table = 0;
    unsigned beforeZeni = 0;
    unsigned beforeCount = 0;
    unsigned expectedZeni = 0;
    unsigned expectedCount = 0;
    unsigned afterZeni = 0;
    unsigned afterCount = 0;
    std::uint64_t deadline = 0;
    bool buying = false;
    unsigned resultCode = 0;
    bool replied = false;
    bool replySuccess = false;
};

struct Bridge
{
    std::wstring directory = Directory();
    std::string session;
    std::uint64_t serial = 0;
    std::uint64_t poll = 0;
    std::uint64_t actionUntil = 0;
    std::uint64_t seq = 0;
    unsigned character = 0;
    unsigned world = 0;
    SERIAL_HANDLE target = INVALID_SERIAL_ID;
    bool moving = false;
    bool camera = false;
    std::uint64_t manualCameraUntil = 0;
    Area area;
    TradeState trade;
    CTradeCart* observedCart = nullptr;
    bool cartBuying = false;
    bool cartSelling = false;
    bool cartBuyKnown = false;
    bool cartSellKnown = false;
    const char* status = "idle";
    const char* reason = "ready";
};

Bridge& State()
{
    static Bridge state;
    return state;
}

unsigned MapId(RwV3d pos)
{
    auto* scene = GetSceneManager();
    if (!scene || !scene->GetWorld())
        return NoTable;
    return scene->GetWorld()->GetMapNameCode(pos);
}

std::string MapName(unsigned id)
{
    auto* tables = API_GetTableContainer();
    if (!tables || !tables->GetTextAllTable())
        return {};
    auto* names = tables->GetTextAllTable()->GetMapNameTbl();
    std::wstring name;
    if (names && (names->GetAreaName(id, &name) || names->GetSectorName(id, &name) || names->GetZoneName(id, &name)))
        return Utf8(name.c_str());
    return {};
}

void Stop(Bridge& bridge)
{
    if (bridge.moving)
        CNtlSLEventGenerator::KeyboardMoveStop();
    if (bridge.target != INVALID_SERIAL_ID && Logic_GetAvatarTargetHandle() == bridge.target)
        Logic_SobTarget(INVALID_SERIAL_ID, INVALID_BYTE);
    bridge.moving = false;
    bridge.target = INVALID_SERIAL_ID;
    bridge.actionUntil = 0;
}

void Invalidate(bool canStop = true)
{
    auto& bridge = State();
    if (canStop && bridge.actionUntil && GetNtlSLGlobal()->GetSobAvatar())
        Stop(bridge);
    bridge.session.clear();
    bridge.actionUntil = 0;
    bridge.moving = false;
    bridge.target = INVALID_SERIAL_ID;
    bridge.poll = 0;
}

const char* GroundRoute(CNtlSobAvatar& avatar, const Area& area, RwV3d& destination)
{
    const auto current = avatar.GetPosition();
    const auto distance = DistanceXZ(current, destination);
    if (!std::isfinite(distance) || distance > MaxStep)
        return "choose_a_shorter_segment";
    if (distance < .25f)
        return "already_at_destination";

    auto* scene = GetSceneManager();
    if (!scene || !scene->GetAvailablePos(destination))
        return "destination_not_loaded";

    const unsigned samples = static_cast<unsigned>(std::ceil(distance / 2.0f));
    auto former = current;
    const float sideX = -(destination.z - current.z) / distance * .40f;
    const float sideZ = (destination.x - current.x) / distance * .40f;
    for (unsigned i = 1; i <= samples; ++i)
    {
        const float share = static_cast<float>(i) / samples;
        RwV3d point{current.x + (destination.x - current.x) * share, former.y,
            current.z + (destination.z - current.z) * share};
        SWorldHeightStuff height = {};
        RwV3d normal = {};
        if (!Logic_GetWorldHeight(&point, height, &normal) || !std::isfinite(height.fFinialHeight))
            return "terrain_height_unavailable";
        point.y = height.fFinialHeight;
        if (!area.Contains(point, MapId(point)) || !Logic_IsMoveWorldArea(&avatar, former, point))
            return "outside_permitted_ground";
        if (normal.y < .61f || std::fabs(point.y - former.y) > DistanceXZ(former, point) * 1.05f + .50f)
            return "ground_too_steep";
        for (int side = -1; side <= 1; ++side)
        {
            RwV3d from{former.x + sideX * side, former.y + .90f, former.z + sideZ * side};
            RwV3d to{point.x + sideX * side, point.y + .90f, point.z + sideZ * side};
            if (Logic_IsCollisionLine(from, to))
                return "collision_on_segment";
        }
        former = point;
    }
    destination = former;
    return nullptr;
}

bool Observable(CNtlSobActor& actor, const RwV3d& origin)
{
    if (!actor.GetSobProxy() || !std::isfinite(DistanceXZ(origin, actor.GetPosition())) ||
        DistanceXZ(origin, actor.GetPosition()) > VisibleRange)
        return false;
    auto* camera = GetNtlGameCameraManager()->GetCamera();
    if (!camera)
        return false;
    RwSphere bounds;
    bounds.center = actor.GetPosition();
    bounds.radius = actor.GetSobProxy()->GetPLEntityHeight();
    return RwCameraFrustumTestSphere(camera->GetCamera(), &bounds) != rwSPHEREOUTSIDE;
}

CNtlSobActor* ActorFor(unsigned handle, unsigned objectClass)
{
    auto* sob = GetNtlSobManager()->GetSobObject(handle);
    return sob && sob->GetClassID() == objectClass ? static_cast<CNtlSobActor*>(sob) : nullptr;
}

#include "PonteEstado.inl"
#include "PonteComercio.inl"

bool ObservableHostile(CNtlSobAvatar& avatar, CNtlSobActor& target)
{
    const auto handle = target.GetSerialID();
    return !target.IsDie() && Observable(target, avatar.GetPosition()) &&
        Logic_CanTargetted(&target) && Logic_CanAttacked(&target) &&
        Logic_IsEnemyTargetFromAvatarActor(handle) && !Logic_isEnemyTargetOcclusion(handle);
}

const char* UseSkill(Bridge& bridge, CNtlSobAvatar& avatar, const Command& cmd)
{
    Area scope;
    unsigned table = 0;
    unsigned targetId = 0;
    if (cmd.args.size() < 2 || !Unsigned(cmd.args[0]) || !Unsigned(cmd.args[1]) ||
        !Number(cmd.args[0], table) || !Number(cmd.args[1], targetId) || !ParseArea(cmd.args, 2, scope))
        return "invalid_skill_command";

    auto* skills = avatar.GetSkillContainer();
    auto* skill = skills ? skills->GetSkillFromTableId(table) : nullptr;
    auto* attr = skill ? static_cast<CNtlSobSkillAttr*>(skill->GetSobAttr()) : nullptr;
    auto* row = attr ? attr->GetSkillTbl() : nullptr;
    auto* icon = skill ? skill->GetIcon() : nullptr;
    if (!row || !icon || icon->GetIconState() != CNtlSobIcon::ICON_STATE_USEABLE)
        return "skill_not_ready";
    const auto origin = avatar.GetPosition();
    if (!scope.Contains(origin, MapId(origin)))
        return "avatar_outside_permitted_area";

    if (row->byAppoint_Target == DBO_SKILL_APPOINT_TARGET_SELF)
    {
        const auto type = row->bySkill_Active_Type;
        if (targetId || (type != SKILL_ACTIVE_TYPE_BB && type != SKILL_ACTIVE_TYPE_DH && type != SKILL_ACTIVE_TYPE_HOT))
            return "unsupported_self_skill";
    }
    else if (row->byAppoint_Target == DBO_SKILL_APPOINT_TARGET_TARGET)
    {
        auto* target = ActorFor(targetId, SLCLASS_MONSTER);
        if (!target || !ObservableHostile(avatar, *target) || !GetNtlWorldConcept()->IsEnableAction(E_ACTION_ATTACK) ||
            !scope.Contains(target->GetPosition(), MapId(target->GetPosition())) || row->bDash_Able ||
            DistanceXZ(origin, target->GetPosition()) > row->fUse_Range_Max)
            return "skill_target_outside_permitted_range";
        if (!Logic_SobTarget(targetId, INVALID_BYTE))
            return "skill_target_refused";
        bridge.target = targetId;
        bridge.actionUntil = cmd.expires;
        bridge.area = scope;
    }
    else
    {
        return "ground_target_skill_not_supported";
    }
    return Logic_UseProc(skill->GetSerialID()) ? nullptr : "skill_refused";
}

const char* Apply(Bridge& bridge, CNtlSobAvatar& avatar, const Command& cmd)
{
    if (cmd.mode == "stop" && cmd.args.empty())
    {
        Stop(bridge);
        return nullptr;
    }
    if (!Focused())
        return "window_not_focused";
    if (avatar.IsDie() || !Logic_GetLp(&avatar))
        return "avatar_unable_to_act";
    if (cmd.mode == "dialog_choose" || cmd.mode == "dialog_confirm")
        return QuestDialogAction(cmd);
    if (cmd.mode == "shop_buy" || cmd.mode == "shop_sell")
        return ShopAction(bridge, avatar, cmd);
    if (Logic_IsDirectMode(&avatar) || Logic_IsClickDisable() ||
        avatar.IsAirMode() || Logic_IsVehicleDriver(&avatar))
        return "avatar_not_in_ground_control";

    if (cmd.mode == "use_item")
        return UseRecovery(avatar, cmd);
    if (cmd.mode == "skill")
        return UseSkill(bridge, avatar, cmd);

    Area scope;
    const auto origin = avatar.GetPosition();
    if (cmd.mode == "move" || cmd.mode == "probe")
    {
        RwV3d destination = origin;
        if (cmd.args.size() < 2 || !Number(cmd.args[0], destination.x) ||
            !Number(cmd.args[1], destination.z) || !ParseArea(cmd.args, 2, scope))
            return "invalid_move";
        if (!scope.Contains(origin, MapId(origin)))
            return "avatar_outside_permitted_area";
        if (!GetNtlWorldConcept()->IsEnableAction(E_ACTION_PICK_WORLD) || !avatar.CanMove() ||
            !Logic_CanKeybaordInput_in_Tutorial(ETL_KEYBOARD_INPUT_TYPE_MOVE))
            return "movement_not_allowed";
        const auto* problem = GroundRoute(avatar, scope, destination);
        if (problem)
            return problem;
        if (cmd.mode == "move")
        {
            if (bridge.target != INVALID_SERIAL_ID && Logic_GetAvatarTargetHandle() == bridge.target)
                Logic_SobTarget(INVALID_SERIAL_ID, INVALID_BYTE);
            bridge.target = INVALID_SERIAL_ID;
            CNtlSLEventGenerator::TerrainClick(destination);
            bridge.moving = true;
            bridge.area = scope;
            bridge.actionUntil = cmd.expires;
        }
        return nullptr;
    }

    unsigned id = 0;
    if (cmd.args.empty() || !Unsigned(cmd.args[0]) || !Number(cmd.args[0], id) ||
        !ParseArea(cmd.args, 1, scope))
        return "invalid_target";

    const unsigned cls = cmd.mode == "interact" ? SLCLASS_NPC :
        cmd.mode == "loot" ? SLCLASS_WORLD_ITEM : SLCLASS_MONSTER;
    auto* target = ActorFor(id, cls);
    if (!target || !Observable(*target, origin) || target->IsDie() ||
        !scope.Contains(target->GetPosition(), MapId(target->GetPosition())) || !scope.Contains(origin, MapId(origin)))
        return "target_not_observed_in_permitted_area";
    const auto distance = DistanceXZ(origin, target->GetPosition());

    if (cmd.mode == "interact")
    {
        if (!target->CanClick() || !Logic_IsCommunityActor(target) ||
            !Logic_CanActorCommunity(&avatar, target, Logic_GetCommunityRange(target)))
            return "npc_outside_interaction_range";
        if (!Logic_SobTarget(id, INVALID_BYTE))
            return "npc_selection_refused";
        Logic_BeginActorCommunity(&avatar, target);
        return nullptr;
    }

    if (cmd.mode == "loot")
    {
        if (distance > 2.0f || !GetNtlWorldConcept()->IsEnableAction(E_ACTION_LOOTING))
            return "loot_outside_pickup_range";
        return Logic_WorldItemLooting(target) ? nullptr : "pickup_refused";
    }

    if (cmd.mode != "attack" && cmd.mode != "target")
        return "unsupported_command";
    if (!GetNtlWorldConcept()->IsEnableAction(E_ACTION_TARGETTING) || !Logic_CanTargetted(target) ||
        !Logic_CanAttacked(target) || !Logic_IsEnemyTargetFromAvatarActor(id) ||
        Logic_isEnemyTargetOcclusion(id) || distance > 35.0f)
        return "enemy_not_targetable";
    if (cmd.mode == "attack" && (!GetNtlWorldConcept()->IsEnableAction(E_ACTION_ATTACK) ||
        !target->CanHurted() || distance > Logic_GetAttackRange(&avatar, id)))
        return "enemy_outside_attack_range";
    if (!Logic_SobTarget(id, INVALID_BYTE))
        return "enemy_selection_refused";
    if (cmd.mode == "attack")
        CNtlSLEventGenerator::SobAttackSelect(id);
    bridge.target = id;
    bridge.area = scope;
    bridge.actionUntil = cmd.expires;
    return nullptr;
}

void AppendEntities(std::ostream& out, CNtlSobAvatar& avatar)
{
    const auto origin = avatar.GetPosition();
    bool comma = false;
    unsigned count = 0;
    const auto append = [&](unsigned objectClass, const char* kind)
    {
        auto* group = GetNtlSobManager()->GetSobGroup(objectClass);
        if (!group)
            return;
        for (const auto& entry : group->GetObjects())
        {
            if (count >= 144)
                break;
            auto* actor = static_cast<CNtlSobActor*>(entry.second);
            if (!actor || !Observable(*actor, origin))
                continue;
            unsigned table = NoTable;
            const sITEM_TBLDAT* dropRow = nullptr;
            CNtlSobWorldItemAttr* drop = nullptr;
            const char* entityKind = kind;
            bool merchant = false;
            if (objectClass == SLCLASS_MONSTER)
            {
                auto* row = static_cast<CNtlSobMonsterAttr*>(actor->GetSobAttr())->GetMobTbl();
                if (row)
                    table = row->tblidx;
            }
            else if (objectClass == SLCLASS_NPC)
            {
                auto* row = static_cast<CNtlSobNpcAttr*>(actor->GetSobAttr())->GetNpcTbl();
                if (row)
                {
                    table = row->tblidx;
                    merchant = (row->dwFunc_Bit_Flag & (NPC_FUNC_FLAG_MERCHANT | NPC_FUNC_FLAG_DOJO_MERCHANT)) != 0;
                }
            }
            else
            {
                drop = static_cast<CNtlSobWorldItemAttr*>(actor->GetSobAttr());
                if (drop->IsMoney())
                    entityKind = "zeni";
                else if (drop->IsIdentified())
                {
                    dropRow = drop->GetItemTbl();
                    if (dropRow)
                        table = dropRow->tblidx;
                }
            }
            if (comma)
                out << ',';
            comma = true;
            ++count;
            out << "{\"id\":" << actor->GetSerialID() << ",\"table_id\":" << table << ",\"kind\":\"" << entityKind
                << "\",\"name\":";
            Quote(out, Utf8(Logic_GetName(actor)));
            out << ',';
            Position(out, actor->GetPosition());
            out << ",\"dead\":" << (actor->IsDie() ? "true" : "false");
            if (objectClass == SLCLASS_NPC)
                out << ",\"merchant\":" << (merchant ? "true" : "false");
            if (objectClass == SLCLASS_MONSTER)
                out << ",\"lp\":" << Logic_GetLp(actor) << ",\"lp_max\":" << Logic_GetMaxLp(actor)
                    << ",\"level\":" << static_cast<unsigned>(Logic_GetLevel(actor))
                    << ",\"attack_range\":" << Logic_GetAttackRange(&avatar, actor->GetSerialID());
            if (drop)
            {
                out << ",\"identified\":" << (drop->IsIdentified() ? "true" : "false");
                if (drop->IsMoney())
                    out << ",\"amount\":" << drop->GetMoney();
                else if (dropRow)
                    out << ",\"quality_id\":" << drop->GetRank() << ",\"class_flags\":" << dropRow->dwNeed_Class_Bit_Flag
                        << ",\"required_level\":" << static_cast<unsigned>(dropRow->byNeed_Min_Level);
            }
            out << '}';
        }
    };
    append(SLCLASS_NPC, "npc");
    append(SLCLASS_MONSTER, "monster");
    append(SLCLASS_WORLD_ITEM, "drop");
}

void AppendInventory(std::ostream& out, CNtlSobAvatar& avatar)
{
    auto* inventory = avatar.GetInventory();
    unsigned free = 0;
    bool comma = false;
    out << ",\"inventory\":[";
    if (inventory)
    {
        const auto append = [&](CNtlSobItem* item, bool equipped, int bag, int slot)
        {
            if (!item || !item->GetSobAttr())
                return;
            auto* attr = static_cast<CNtlSobItemAttr*>(item->GetSobAttr());
            const auto* row = attr->GetItemTbl();
            const auto recovery = ReadRecovery(row);
            if (comma)
                out << ',';
            comma = true;
            out << "{\"id\":" << item->GetSerialID() << ",\"table_id\":" << attr->GetTblIdx()
                << ",\"quantity\":" << static_cast<unsigned>(attr->GetStackNum()) << ",\"quality_id\":"
                << static_cast<unsigned>(attr->GetRank()) << ",\"identified\":"
                << (attr->IsNeedToIdentify() ? "false" : "true") << ",\"equipped\":"
                << (equipped ? "true" : "false") << ",\"equipment\":"
                << (attr->IsEquipItem() ? "true" : "false") << ",\"bag\":" << bag
                << ",\"slot\":" << slot << ",\"cooldown_ms\":" << RemainingMs(item->GetIcon())
                << ",\"shared_cooldown_flags\":" << recovery.shared << ",\"restore_lp\":" << recovery.lp
                << ",\"restore_ep\":" << recovery.ep;
            if (row)
            {
                out << ",\"name\":";
                Quote(out, Utf8(Logic_GetItemName(row->tblidx)));
                out << ",\"class_flags\":" << row->dwNeed_Class_Bit_Flag
                    << ",\"required_level\":" << static_cast<unsigned>(row->byNeed_Min_Level)
                    << ",\"sell_price\":" << row->dwSell_Price
                    << ",\"locked\":" << (attr->GetRestrictState() != ITEM_RESTRICT_STATE_TYPE_NONE ? "true" : "false")
                    << ",\"quest_item\":" << (row->byItem_Type == ITEM_TYPE_QUEST ? "true" : "false")
                    << ",\"favorite\":" << (roclient::IsRoActive() ? "null" : "false")
                    << ",\"sellable\":" << (!equipped && !roclient::IsRoActive() && SaleEligible(*attr) ? "true" : "false");
            }
            out << '}';
        };
        for (int bag = 0; bag < NTL_MAX_BAGSLOT_COUNT; ++bag)
        {
            auto* item = static_cast<CNtlSobItem*>(GetNtlSobManager()->GetSobObject(inventory->GetBagItem(bag)));
            if (!item)
                continue;
            for (int slot = 0; slot < item->GetChildNum(); ++slot)
            {
                auto* child = item->GetChildItem(slot);
                if (child)
                    append(child, false, bag, slot);
                else
                    ++free;
            }
        }
        for (int slot = 0; slot < NTL_MAX_EQUIP_ITEM_SLOT; ++slot)
        {
            auto* item = static_cast<CNtlSobItem*>(GetNtlSobManager()->GetSobObject(inventory->GetEquipItem(slot)));
            if (item)
                append(item, true, -1, slot);
        }
    }
    out << "],\"free_slots\":" << free;
}

void Snapshot(Bridge& bridge, CNtlSobAvatar& avatar, std::uint64_t now, unsigned map, bool focused)
{
    const auto playerClass = static_cast<unsigned>(Logic_GetPlayerClass(&avatar));
    const auto race = static_cast<unsigned>(Logic_GetPlayerRace(&avatar));
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << std::fixed << std::setprecision(3) << "{\"schema\":1,\"session\":";
    Quote(out, bridge.session);
    out << ",\"capabilities\":[\"stop\",\"move\",\"probe\",\"target\",\"attack\",\"interact\",\"loot\","
           "\"use_item\",\"skill\",\"dialog_choose\",\"dialog_confirm\"";
    if (!roclient::IsRoActive())
        out << ",\"shop_buy\",\"shop_sell\"";
    out << "],\"timestamp_ms\":" << now << ",\"focused\":" << (focused ? "true" : "false")
        << ",\"world_id\":" << bridge.world << ",\"instance_id\":" << bridge.world
        << ",\"world_table_id\":" << Logic_GetActiveWorldTableId() << ",\"map_id\":" << map
        << ",\"map_name\":";
    Quote(out, MapName(map));
    out << ",\"character\":{\"id\":" << bridge.character << ",\"name\":";
    Quote(out, Utf8(Logic_GetName(&avatar)));
    out << ",\"level\":" << static_cast<unsigned>(Logic_GetLevel(&avatar)) << ",\"class_id\":" << playerClass
        << ",\"race_id\":" << race << ",\"class_flag\":" << (playerClass < 32 ? 1u << playerClass : 0)
        << ",\"race_flag\":" << (race < 32 ? 1u << race : 0)
        << ",\"lp\":" << Logic_GetLp(&avatar) << ",\"lp_max\":" << Logic_GetMaxLp(&avatar)
        << ",\"ep\":" << Logic_GetEp(&avatar) << ",\"ep_max\":" << Logic_GetMaxEp(&avatar)
        << ",\"zeni\":" << Logic_GetZenny() << ",\"run_speed\":" << Logic_GetFrontRunSpeed(&avatar)
        << ",\"airborne\":" << (avatar.IsAirMode() ? "true" : "false") << ',';
    Position(out, avatar.GetPosition());
    out << "},\"target_id\":" << Logic_GetAvatarTargetHandle() << ",\"entities\":[";
    AppendEntities(out, avatar);
    out << ']';
    AppendInventory(out, avatar);
    AppendSkills(out, avatar);
    AppendQuests(out, avatar);
    AppendShop(out, avatar, bridge.trade);
    const bool tutorial = GetNtlWorldConcept()->IsActivePlayConcept(WORLD_PLAY_TUTORIAL) != 0;
    out << ",\"tutorial\":{\"active\":" << (tutorial ? "true" : "false")
        << ",\"movement_allowed\":" << (Logic_CanKeybaordInput_in_Tutorial(ETL_KEYBOARD_INPUT_TYPE_MOVE) ? "true" : "false")
        << ",\"targeting_allowed\":" << (Logic_CanKeybaordInput_in_Tutorial(ETL_KEYBOARD_INPUT_TYPE_TARGETING) ? "true" : "false")
        << '}';
    out << ",\"result\":{\"seq\":" << bridge.seq << ",\"status\":\"" << bridge.status << "\",\"reason\":\""
        << bridge.reason << "\"}}\n";
    Publish(bridge.directory + StateFile, out.str());
}
} // namespace

void Tick(CNtlSobAvatar* avatar, RwReal elapsed)
{
    auto& bridge = State();
    const auto monotonic = GetTickCount64();
    if (!avatar || !Loopback() || bridge.directory.empty())
    {
        if (!bridge.session.empty())
            Invalidate(false);
        return;
    }
    const auto now = UnixMs();
    const bool focused = Focused();
    if (bridge.actionUntil && (!focused || bridge.actionUntil < now))
    {
        Stop(bridge);
        bridge.status = "stopped";
        bridge.reason = focused ? "lease_expired" : "focus_lost";
    }
    if (bridge.camera && ((GetAsyncKeyState(VK_LBUTTON) & 0x8000) || (GetAsyncKeyState(VK_RBUTTON) & 0x8000)))
        bridge.manualCameraUntil = monotonic + 1200;
    if (bridge.camera && bridge.moving && focused && monotonic > bridge.manualCameraUntil &&
        GetNtlWorldConcept()->IsEnableAction(E_ACTION_CAMERA_CONTROL))
    {
        auto* camera = GetNtlGameCameraManager();
        if (camera && !camera->IsActiveFreeCamera())
        {
            auto dir = avatar->GetDirection();
            const float diff = std::remainder(CNtlMath::LineToAngleY(&dir) - camera->GetYaw(), 360.0f);
            const float delta = 90.0f * (std::min)(elapsed, .05f);
            if (std::isfinite(diff) && std::fabs(diff) > 3.0f && delta > 0)
                camera->AddYaw((std::max)(-delta, (std::min)(diff, delta)));
        }
    }
    if (monotonic < bridge.poll)
        return;
    bridge.poll = monotonic + 180;
    if (!PlainFile(bridge.directory + EnabledFile))
    {
        if (!bridge.session.empty())
            Invalidate();
        bridge.poll = monotonic + 1000;
        return;
    }
    bridge.camera = PlainFile(bridge.directory + CameraFile);

    const auto character = avatar->GetCharID();
    const auto world = Logic_GetActiveWorldId();
    if (bridge.session.empty() || bridge.character != character || bridge.world != world)
    {
        if (bridge.actionUntil)
            Stop(bridge);
        bridge.session = std::to_string(GetCurrentProcessId()) + "-" + std::to_string(now) + "-" +
            std::to_string(++bridge.serial);
        bridge.character = character;
        bridge.world = world;
        bridge.seq = 0;
        bridge.status = "idle";
        bridge.reason = "ready";
    }

    const auto origin = avatar->GetPosition();
    const auto map = MapId(origin);
    CheckTrade(bridge, *avatar);
    const auto* target = bridge.target != INVALID_SERIAL_ID ? ActorFor(bridge.target, SLCLASS_MONSTER) : nullptr;
    if (bridge.actionUntil && (!bridge.area.Contains(origin, map) ||
        (target && !bridge.area.Contains(target->GetPosition(), MapId(target->GetPosition())))))
    {
        Stop(bridge);
        bridge.status = "stopped";
        bridge.reason = "area_boundary";
    }
    Command cmd;
    if (ReadCommand(bridge.directory + CommandFile, cmd) && cmd.session == bridge.session &&
        cmd.character == character && cmd.world == world && cmd.seq > bridge.seq)
    {
        bridge.seq = cmd.seq;
        if (cmd.expires < now || cmd.expires - now > MaxLeaseMs)
        {
            bridge.status = "rejected";
            bridge.reason = "expired_or_long_lease";
        }
        else
        {
            const auto* error = Apply(bridge, *avatar, cmd);
            bridge.status = error ? "rejected" : "accepted";
            bridge.reason = error ? error : "dispatched";
        }
    }
    Snapshot(bridge, *avatar, now, map, focused);
}

void LeaveWorld()
{
    if (!State().session.empty())
        Invalidate(Loopback());
}

void ShopResponse(bool buying, unsigned merchant, unsigned result, bool success)
{
    auto& trade = State().trade;
    if (trade.status == TradeStatus::Pending && trade.buying == buying && trade.merchant == merchant)
    {
        trade.replied = true;
        trade.replySuccess = success;
        trade.resultCode = result;
    }
}

void ShopCartObserved(CTradeCart* cart, bool buying, bool occupied)
{
    auto& bridge = State();
    if (bridge.directory.empty() || !PlainFile(bridge.directory + EnabledFile))
        return;
    if (bridge.observedCart != cart)
    {
        bridge.observedCart = cart;
        bridge.cartBuyKnown = false;
        bridge.cartSellKnown = false;
    }
    if (buying)
    {
        bridge.cartBuyKnown = true;
        bridge.cartBuying = occupied;
    }
    else
    {
        bridge.cartSellKnown = true;
        bridge.cartSelling = occupied;
    }
}
} // namespace dbo_agente
