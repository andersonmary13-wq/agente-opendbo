// Included by PonteCliente.inl after the native inventory readers.
struct OpenShop
{
    CNtlSobActor* actor = nullptr;
    const sNPC_TBLDAT* row = nullptr;
    bool cartClear = false;
};

OpenShop ReadShop(CNtlSobAvatar& avatar)
{
    auto* manager = GetDialogManager();
    if (!manager || roclient::IsRoActive())
        return {};
    auto* shop = static_cast<CNPCShop*>(manager->GetDialog(DIALOG_NPCSHOP));
    auto* cart = static_cast<CTradeCart*>(manager->GetDialog(DIALOG_SHOPING_CART));
    if (!shop || !cart || !shop->IsShow() || !cart->IsShow() || shop->GetShopType() != CNPCShop::SHOP_TYPE_NORMAL ||
        shop->GetNPCSerial() != cart->GetTargetSerial())
        return {};

    auto* actor = ActorFor(shop->GetNPCSerial(), SLCLASS_NPC);
    if (!actor || actor->IsDie() || !Observable(*actor, avatar.GetPosition()) ||
        !Logic_CanActorCommunity(&avatar, actor, Logic_GetCommunityRange(actor)))
        return {};

    const auto* attr = static_cast<CNtlSobNpcAttr*>(actor->GetSobAttr());
    const auto& bridge = State();
    return {actor, attr ? attr->GetNpcTbl() : nullptr,
        bridge.observedCart == cart && bridge.cartBuyKnown && bridge.cartSellKnown &&
        !bridge.cartBuying && !bridge.cartSelling};
}

const sITEM_TBLDAT* Offer(const sNPC_TBLDAT& npc, unsigned tab, unsigned slot)
{
    if (tab >= NTL_MAX_MERCHANT_TAB_COUNT || slot >= NTL_MAX_MERCHANT_COUNT ||
        !npc.amerchant_Tblidx[tab] || npc.amerchant_Tblidx[tab] == INVALID_TBLIDX)
        return nullptr;
    const auto* goods = Logic_GetMerchantDataFromTable(npc.amerchant_Tblidx[tab]);
    if (!goods || goods->bySell_Type != MERCHANT_SELL_TYPE_ITEM || !goods->aitem_Tblidx[slot] ||
        goods->aitem_Tblidx[slot] == INVALID_TBLIDX)
        return nullptr;
    return Logic_GetItemDataFromTable(goods->aitem_Tblidx[slot]);
}

struct BagInspection
{
    unsigned count = 0;
    unsigned free = 0;
    CNtlSobItemAttr* selected = nullptr;
    int bag = -1;
    int slot = -1;
};

BagInspection InspectBag(CNtlSobAvatar& avatar, unsigned tableId, unsigned serial = INVALID_SERIAL_ID)
{
    BagInspection result;
    auto* inventory = avatar.GetInventory();
    if (!inventory)
        return result;
    for (int bag = 0; bag < NTL_MAX_BAGSLOT_COUNT; ++bag)
    {
        auto* container = static_cast<CNtlSobItem*>(GetNtlSobManager()->GetSobObject(inventory->GetBagItem(bag)));
        if (!container)
            continue;
        for (int slot = 0; slot < container->GetChildNum(); ++slot)
        {
            auto* child = container->GetChildItem(slot);
            if (!child)
            {
                ++result.free;
                continue;
            }
            auto* attr = static_cast<CNtlSobItemAttr*>(child->GetSobAttr());
            if (!attr || attr->GetTblIdx() != tableId)
                continue;
            result.count += attr->GetStackNum();
            if (child->GetSerialID() == serial)
            {
                result.selected = attr;
                result.bag = bag;
                result.slot = slot;
            }
        }
    }
    return result;
}

bool SaleEligible(CNtlSobItemAttr& item)
{
    const auto* row = item.GetItemTbl();
    if (!row || !row->dwSell_Price || item.IsNeedToIdentify() || row->byItem_Type == ITEM_TYPE_QUEST ||
        item.GetRestrictState() != ITEM_RESTRICT_STATE_TYPE_NONE || !Logic_IsCanSellItem(&item))
        return false;
    const auto recovery = ReadRecovery(row);
    return recovery.lp == 0 && recovery.ep == 0;
}

bool ShopPacketPending()
{
    auto* locks = API_GetSLPacketLockManager();
    return !locks || locks->IsLock_withoutMessage(GU_SHOP_BUY_RES) ||
        locks->IsLock_withoutMessage(GU_SHOP_SELL_RES);
}

const char* ShopAction(Bridge& bridge, CNtlSobAvatar& avatar, const Command& cmd)
{
    const bool buying = cmd.mode == "shop_buy";
    if (cmd.args.size() != (buying ? 9u : 7u))
        return "invalid_shop_command";
    unsigned values[9] = {};
    for (size_t index = 0; index < cmd.args.size(); ++index)
    {
        if (!Unsigned(cmd.args[index]) || !Number(cmd.args[index], values[index]))
            return "invalid_shop_command";
    }
    const auto shop = ReadShop(avatar);
    if (!shop.row || !shop.actor || shop.actor->GetSerialID() != values[0])
        return "native_shop_not_open";
    if (!shop.cartClear || GetIconMoveManager()->IsActive())
        return "manual_shop_cart_in_use";
    if (ShopPacketPending() || bridge.trade.status == TradeStatus::Pending ||
        bridge.trade.status == TradeStatus::Uncertain)
        return "shop_transaction_unresolved";

    const auto table = values[buying ? 3 : 2];
    const auto quantity = values[buying ? 4 : 3];
    const auto price = values[buying ? 5 : 4];
    const auto balance = values[buying ? 6 : 5];
    const auto count = values[buying ? 7 : 6];
    if (!quantity || quantity > 255 || !price || balance != Logic_GetZenny())
        return "shop_quote_changed";
    const auto bag = InspectBag(avatar, table, buying ? INVALID_SERIAL_ID : values[1]);
    if (bag.count != count)
        return "shop_inventory_changed";

    std::uint64_t total = static_cast<std::uint64_t>(quantity) * price;
    bool sent = false;
    unsigned expectedBalance = 0;
    unsigned expectedCount = 0;
    auto* packets = GetDboGlobal()->GetGamePacketGenerator();
    if (buying)
    {
        const auto* row = Offer(*shop.row, values[1], values[2]);
        const auto recovery = ReadRecovery(row);
        if (!row || row->tblidx != table || row->dwCost != price || quantity > row->byMax_Stack ||
            (recovery.lp <= 0 && recovery.ep <= 0))
            return "shop_recovery_offer_changed";
        if (!bag.free)
            return "shop_needs_free_bag_slot";
        if (total + values[8] > balance)
            return "shop_zeni_reserve";
        expectedBalance = balance - static_cast<unsigned>(total);
        expectedCount = count + quantity;
        sSHOP_BUY_CART entry = {};
        entry.byMerchantTab = static_cast<BYTE>(values[1]);
        entry.byItemPos = static_cast<BYTE>(values[2]);
        entry.byStack = static_cast<BYTE>(quantity);
        sSHOP_BUY_CART* entries[NTL_MAX_BUY_SHOPPING_CART] = {&entry};
        sent = packets->SendNPCShopBuy(values[0], entries);
    }
    else
    {
        if (!bag.selected || !SaleEligible(*bag.selected) || bag.selected->GetItemTbl()->dwSell_Price != price ||
            quantity > bag.selected->GetStackNum())
            return "shop_sale_item_protected_or_changed";
        if (balance + total > NTL_CHAR_MAX_SAVE_ZENNY)
            return "shop_wallet_limit";
        const auto place = Logic_WhichBagHasItem(values[1]);
        if (place < CONTAINER_TYPE_BAG_FIRST || place > CONTAINER_TYPE_BAG_LAST)
            return "shop_item_not_in_bag";

        expectedBalance = balance + static_cast<unsigned>(total);
        expectedCount = count - quantity;
        sSHOP_SELL_CART entry = {};
        entry.byPlace = static_cast<BYTE>(place);
        entry.byPos = static_cast<BYTE>(bag.slot);
        entry.byStack = static_cast<BYTE>(quantity);
        sSHOP_SELL_CART* entries[NTL_MAX_SELL_SHOPPING_CART] = {&entry};
        sent = packets->SendNPCShopSell(values[0], entries);
    }
    if (!sent)
        return "shop_dispatch_failed";

    bridge.trade = {TradeStatus::Pending, cmd.session, cmd.seq, cmd.character, values[0], table, balance, count,
        expectedBalance, expectedCount, balance, count, GetTickCount64() + 12000, buying};
    return nullptr;
}

void CheckTrade(Bridge& bridge, CNtlSobAvatar& avatar)
{
    auto& trade = bridge.trade;
    if (trade.character != avatar.GetCharID() ||
        (trade.status != TradeStatus::Pending && trade.status != TradeStatus::Uncertain))
        return;
    trade.afterZeni = Logic_GetZenny();
    trade.afterCount = InspectBag(avatar, trade.table).count;
    if (trade.replied && trade.replySuccess &&
        trade.afterZeni == trade.expectedZeni && trade.afterCount == trade.expectedCount)
        trade.status = TradeStatus::Confirmed;
    else if (trade.replied && !trade.replySuccess &&
        trade.afterZeni == trade.beforeZeni && trade.afterCount == trade.beforeCount)
        trade.status = TradeStatus::Refused;
    else if (GetTickCount64() > trade.deadline)
        trade.status = TradeStatus::Uncertain;
}

void AppendShop(std::ostream& out, CNtlSobAvatar& avatar, const TradeState& trade)
{
    out << ",\"shop\":";
    const auto shop = ReadShop(avatar);
    if (!shop.row)
        out << "null";
    else
    {
        out << "{\"open\":true,\"npc_id\":" << shop.actor->GetSerialID() << ",\"npc_table_id\":" << shop.row->tblidx
            << ",\"zeni\":" << Logic_GetZenny() << ",\"name\":";
        Quote(out, Utf8(Logic_GetName(shop.actor)));
        out << ",\"cart_clear\":" << (shop.cartClear ? "true" : "false") << ",\"offers\":[";
        bool comma = false;
        for (unsigned tab = 0; tab < NTL_MAX_MERCHANT_TAB_COUNT; ++tab)
        {
            for (unsigned slot = 0; slot < NTL_MAX_MERCHANT_COUNT; ++slot)
            {
                const auto* row = Offer(*shop.row, tab, slot);
                if (!row)
                    continue;
                const auto recovery = ReadRecovery(row);
                if (comma)
                    out << ',';
                comma = true;
                out << "{\"id\":" << tab * 256 + slot << ",\"tab\":" << tab << ",\"slot\":" << slot
                    << ",\"table_id\":" << row->tblidx << ",\"name\":";
                Quote(out, Utf8(Logic_GetItemName(row->tblidx)));
                out << ",\"price\":" << row->dwCost << ",\"stock\":null,\"max_stack\":" << static_cast<unsigned>(row->byMax_Stack)
                    << ",\"restore_lp\":" << recovery.lp << ",\"restore_ep\":" << recovery.ep << '}';
            }
        }
        out << "]}";
    }
    out << ",\"transaction\":";
    if (trade.status == TradeStatus::None || trade.character != avatar.GetCharID())
    {
        out << "null";
        return;
    }
    out << "{\"session\":";
    Quote(out, trade.session);
    const char* status = trade.status == TradeStatus::Confirmed ? "confirmed" :
        trade.status == TradeStatus::Refused ? "refused" : trade.status == TradeStatus::Uncertain ? "uncertain" : "pending";
    out << ",\"seq\":" << trade.seq << ",\"kind\":\"" << (trade.buying ? "shop_buy" : "shop_sell")
        << "\",\"status\":\"" << status << "\",\"table_id\":" << trade.table
        << ",\"before_zeni\":" << trade.beforeZeni << ",\"after_zeni\":" << trade.afterZeni
        << ",\"before_count\":" << trade.beforeCount << ",\"after_count\":" << trade.afterCount
        << ",\"reply_received\":" << (trade.replied ? "true" : "false") << ",\"result_code\":";
    if (trade.replied)
        out << trade.resultCode;
    else
        out << "null";
    out << '}';
}
