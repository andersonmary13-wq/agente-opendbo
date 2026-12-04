// Included inside dbo_agente's implementation; it uses the existing quest and item controls.
struct QuestDialog
{
    int id = DIALOG_UNKNOWN;
    CNtlPLGui* owner = nullptr;
    roclient::quests::View view;
};

template<class Panel>
bool ReadQuestPanel(int id, QuestDialog& dialog)
{
    auto* manager = GetDialogManager();
    auto* panel = manager && manager->IsOpenDialog(id) ? static_cast<Panel*>(manager->GetDialog(id)) : nullptr;
    if (!panel || !panel->ReadRoQuest(dialog.view))
        return false;
    dialog.id = id;
    dialog.owner = panel;
    return true;
}

bool ReadQuestDialog(QuestDialog& dialog)
{
    return ReadQuestPanel<CQuestRewardGui>(DIALOG_QUESTREWARD, dialog) ||
        ReadQuestPanel<CQuestProposalGui>(DIALOG_QUESTPROPOSAL, dialog) ||
        ReadQuestPanel<CMultiDialogGui>(DIALOG_MULTIDIALOG, dialog);
}

const char* QuestDialogAction(const Command& cmd)
{
    if (cmd.args.size() != 2 || !Unsigned(cmd.args[0]) || !Unsigned(cmd.args[1]))
        return "invalid_quest_dialog_command";
    std::uint64_t epoch = 0;
    unsigned id = 0;
    QuestDialog current;
    if (!Number(cmd.args[0], epoch) || !Number(cmd.args[1], id) || !ReadQuestDialog(current) ||
        current.view.token.epoch != epoch)
        return "quest_dialog_changed";

    using namespace roclient::quests;
    bool sent = false;
    if (cmd.mode == "dialog_choose")
    {
        if (current.id != DIALOG_MULTIDIALOG || id >= current.view.options.size() ||
            !current.view.options[id].enabled)
            return "quest_option_not_available";
        sent = static_cast<CMultiDialogGui*>(current.owner)->ApplyRoQuest(current.view, Action::Choose, id);
    }
    else
    {
        if (!current.view.canConfirm || current.view.token.key.tID != id)
            return "quest_confirmation_not_available";
        if (current.id == DIALOG_QUESTPROPOSAL)
            sent = static_cast<CQuestProposalGui*>(current.owner)->ApplyRoQuest(current.view, Action::Confirm, -1);
        else if (current.id == DIALOG_QUESTREWARD)
            sent = static_cast<CQuestRewardGui*>(current.owner)->ApplyRoQuest(current.view, Action::Confirm, -1);
    }
    return sent ? nullptr : "quest_dialog_refused";
}

void AppendQuestDialog(std::ostream& out)
{
    QuestDialog dialog;
    if (!ReadQuestDialog(dialog))
    {
        out << ",\"dialog\":null";
        return;
    }
    const auto& view = dialog.view;
    const char* kind = dialog.id == DIALOG_QUESTREWARD ? "reward" : dialog.id == DIALOG_QUESTPROPOSAL ? "proposal" : "multi";
    out << ",\"dialog\":{\"kind\":\"" << kind << "\",\"epoch\":" << view.token.epoch
        << ",\"quest_id\":" << view.token.key.tID << ",\"target_id\":" << view.token.target
        << ",\"can_confirm\":" << (view.canConfirm ? "true" : "false") << ",\"selected\":" << view.selected
        << ",\"title\":";
    Quote(out, Utf8(view.title.c_str()));
    out << ",\"body\":";
    Quote(out, Utf8(view.body.c_str()));
    out << ",\"options\":[";
    for (size_t index = 0; index < view.options.size(); ++index)
    {
        const auto& option = view.options[index];
        if (index)
            out << ',';
        out << "{\"index\":" << index << ",\"id\":" << option.id
            << ",\"enabled\":" << (option.enabled ? "true" : "false") << ",\"text\":";
        Quote(out, Utf8(option.text.c_str()));
        out << '}';
    }
    out << "]}";
}

void AppendQuests(std::ostream& out, CNtlSobAvatar& avatar)
{
    auto* agency = avatar.GetQuestAgency();
    auto* completed = agency ? agency->GetCompletedQInfo() : nullptr;
    out << ",\"quests_known\":" << (completed ? "true" : "false") << ",\"completed_quests\":[";
    bool comma = false;
    if (completed)
    {
        const auto& bits = completed->GetCompletedQInfo().abyQCInfo;
        for (unsigned byte = 0; byte < _countof(bits); ++byte)
        {
            if (!bits[byte])
                continue;
            for (unsigned bit = 0; bit < eCOMPLETE_QUEST_QUEST_PER_BYTE; ++bit)
            {
                if (!(bits[byte] & (eCOMPLETE_QUEST_STATE_CLEAR << (bit * eCOMPLETE_QUEST_STATE_MAX))))
                    continue;
                if (comma)
                    out << ',';
                comma = true;
                out << byte * eCOMPLETE_QUEST_QUEST_PER_BYTE + bit;
            }
        }
    }
    out << "],\"quests\":[";
    comma = false;
    if (agency)
    {
        for (const auto& entry : *agency->GetCurTList())
        {
            auto* quest = static_cast<CDboTSCQCtrl*>(entry.second);
            if (!quest)
                continue;
            if (comma)
                out << ',';
            comma = true;
            out << "{\"id\":" << entry.first << ",\"state\":\""
                << (quest->IsFailed() || quest->IsError() ? "failed" : quest->IsSuccess() ? "ready" : "in_progress")
                << "\",\"title\":";
            Quote(out, Utf8(roclient::quests::QuestText(quest->GetTitle()).c_str()));
            out << ",\"objective\":";
            Quote(out, Utf8(roclient::quests::QuestText(quest->GetGoal()).c_str()));
            out << ",\"next_npc_table_id\":" << quest->GetNpcTblidx()
                << ",\"next_world_table_id\":" << quest->GetTargetWorldID() << ",\"position\":{";
            Position(out, quest->GetTargetPosition());
            out << "},\"reward_zeni\":" << quest->GetRewardZeny();
            if (const auto* step = quest->GetCurTSP())
                out << ",\"container_id\":" << static_cast<unsigned>(step->GetID());
            sSTOC_EVT_DB_DATA eventData;
            quest->GetSToCEvtDBData(eventData);
            if (eventData.tcId != NTL_TS_TC_ID_INVALID)
            {
                out << ",\"event_container\":" << static_cast<unsigned>(eventData.tcId)
                    << ",\"event_action\":" << static_cast<unsigned>(eventData.taId) << ",\"event_values\":[";
                for (unsigned index = 0; index < _countof(eventData.m_aUserData); ++index)
                {
                    if (index)
                        out << ',';
                    out << eventData.m_aUserData[index];
                }
                out << ']';
            }
            out << '}';
        }
    }
    out << ']';
    AppendQuestDialog(out);
}

unsigned RemainingMs(CNtlSobIcon* icon)
{
    if (!icon || icon->GetIconState() != CNtlSobIcon::ICON_STATE_COOLING)
        return 0;
    const float seconds = icon->GetMaxCoolingTime() - icon->GetCoolingTime();
    return std::isfinite(seconds) && seconds > 0 && seconds <= 864000.0f
        ? static_cast<unsigned>(std::ceil(seconds * 1000.0f)) : 0;
}

struct Recovery
{
    double lp = 0;
    double ep = 0;
    unsigned shared = 0;
};

Recovery ReadRecovery(const sITEM_TBLDAT* item)
{
    Recovery result;
    auto* tables = API_GetTableContainer();
    if (!item || !tables || item->Use_Item_Tblidx == INVALID_TBLIDX || !tables->GetUseItemTable() ||
        !tables->GetSystemEffectTable())
        return result;
    const auto* use = static_cast<sUSE_ITEM_TBLDAT*>(tables->GetUseItemTable()->FindData(item->Use_Item_Tblidx));
    if (!use || use->byAppoint_Target != DBO_SKILL_APPOINT_TARGET_SELF)
        return result;
    result.shared = use->dwCool_Time_Bit_Flag;
    for (unsigned index = 0; index < _countof(use->aSystem_Effect); ++index)
    {
        if (use->aSystem_Effect[index] == INVALID_TBLIDX)
            continue;
        const auto* row = static_cast<sSYSTEM_EFFECT_TBLDAT*>(tables->GetSystemEffectTable()->FindData(use->aSystem_Effect[index]));
        const auto amount = use->aSystem_Effect_Value[index];
        if (!row || !std::isfinite(amount) || amount < 0 || use->abySystem_Effect_Type[index] != SYSTEM_EFFECT_APPLY_TYPE_VALUE)
            continue;
        if (row->effectCode == ACTIVE_DIRECT_HEAL)
            result.lp += amount;
        else if (row->effectCode == ACTIVE_DIRECT_EP_HEAL)
            result.ep += amount;
    }
    return result;
}

const char* UseRecovery(CNtlSobAvatar& avatar, const Command& cmd)
{
    unsigned id = 0;
    if (cmd.args.size() != 1 || !Unsigned(cmd.args[0]) || !Number(cmd.args[0], id))
        return "invalid_item_handle";
    auto* bag = avatar.GetInventory();
    if (!bag)
        return "inventory_unavailable";
    for (int index = 0; index < NTL_MAX_BAGSLOT_COUNT; ++index)
    {
        auto* item = static_cast<CNtlSobItem*>(GetNtlSobManager()->GetSobObject(bag->GetBagItem(index)));
        if (!item)
            continue;
        for (int slot = 0; slot < item->GetChildNum(); ++slot)
        {
            auto* child = item->GetChildItem(slot);
            if (!child || child->GetSerialID() != id)
                continue;
            auto* attr = static_cast<CNtlSobItemAttr*>(child->GetSobAttr());
            if (!attr || attr->IsNeedToIdentify())
                return "item_needs_identification";
            const auto recovery = ReadRecovery(attr->GetItemTbl());
            if (recovery.lp <= 0 && recovery.ep <= 0)
                return "item_not_confirmed_as_recovery";
            auto* icon = child->GetIcon();
            if (!icon || icon->GetIconState() != CNtlSobIcon::ICON_STATE_USEABLE)
                return "item_not_ready";
            return Logic_UseProc(id) ? nullptr : "recovery_item_refused";
        }
    }
    return "item_not_in_bag";
}

void AppendSkills(std::ostream& out, CNtlSobAvatar& avatar)
{
    out << ",\"skills\":[";
    auto* skills = avatar.GetSkillContainer();
    bool comma = false;
    if (skills)
    {
        for (int slot = 0; slot < skills->GetSkillCount(); ++slot)
        {
            auto* skill = skills->GetSkill(slot);
            auto* row = skills->GetSkillFromTable(slot);
            if (!skill || !row)
                continue;
            auto* icon = skill->GetIcon();
            if (comma)
                out << ',';
            comma = true;
            out << "{\"id\":" << row->tblidx << ",\"name\":";
            Quote(out, Utf8(row->wszNameText));
            out << ",\"active_type\":" << static_cast<unsigned>(row->bySkill_Active_Type)
                << ",\"target_type\":" << static_cast<unsigned>(row->byAppoint_Target)
                << ",\"max_targets\":" << static_cast<unsigned>(row->byApply_Target_Max)
                << ",\"range\":" << row->fUse_Range_Max
                << ",\"lp_cost\":" << row->dwRequire_LP << ",\"ep_cost\":" << row->wRequire_EP
                << ",\"cooldown_ms\":" << RemainingMs(icon)
                << ",\"duration_ms\":" << row->dwKeepTimeInMilliSecs
                << ",\"ready\":" << (icon && icon->GetIconState() == CNtlSobIcon::ICON_STATE_USEABLE ? "true" : "false")
                << '}';
        }
    }
    out << "],\"buffs\":[";
    auto* buffs = avatar.GetBuffContainer();
    comma = false;
    if (buffs)
    {
        for (auto it = buffs->GetBeginBuff(); it != buffs->GetEndBuff(); ++it)
        {
            auto* buff = *it;
            auto* attr = buff ? static_cast<CNtlSobBuffAttr*>(buff->GetSobAttr()) : nullptr;
            if (!attr)
                continue;
            if (comma)
                out << ',';
            comma = true;
            out << "{\"id\":" << attr->GetTblIdx() << ",\"remaining_ms\":" << RemainingMs(buff->GetIcon())
                << ",\"active\":" << (attr->GetBuffActive() ? "true" : "false") << '}';
        }
    }
    out << ']';
}
