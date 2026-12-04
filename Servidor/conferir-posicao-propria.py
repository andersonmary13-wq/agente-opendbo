"""Gera um ensaio C++ com os dois trechos efetivos de ClientSession.cpp."""

import argparse
from pathlib import Path


def trecho_com_chaves(origem, inicio):
    inicio = origem.index(inicio)
    espera = 0
    abertura = origem.index("{", inicio)
    for indice in range(abertura, len(origem)):
        simbolo = origem[indice]
        if simbolo == "{":
            espera += 1
        elif simbolo == "}":
            espera -= 1
            if espera == 0:
                return origem[inicio:indice + 1]
    raise ValueError("Bloco de posição incompleto.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fonte", type=Path)
    parser.add_argument("saida", type=Path)
    args = parser.parse_args()
    fonte = args.fonte.read_text(encoding="latin1")
    namespace = trecho_com_chaves(fonte, "namespace\n{")
    despacho = trecho_com_chaves(fonte, "if (pHeader->wOpCode == UG_POSITION_SNAPSHOT)")
    resposta = trecho_com_chaves(fonte, "if (opcode == UG_POSITION_SNAPSHOT)")
    dados = BASE.replace("@PROTOCOLO@", namespace).replace("@DESPACHO@", despacho).replace("@RESPOSTA@", resposta)
    args.saida.write_text(dados, encoding="utf-8")


BASE = r'''
#include <atomic>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <cstdio>

using WORD = uint16_t;
using DWORD = uint32_t;
using BYTE = uint8_t;
using ULONGLONG = uint64_t;
using HOBJECT = DWORD;
using TBLIDX = DWORD;
constexpr int NTL_SUCCESS = 0;
constexpr BYTE NTL_USER_STATE_IN_GAME = 2;
constexpr BYTE CHARSTATE_DESTMOVE = 6;
ULONGLONG tick = 1010;
ULONGLONG GetTickCount64() { return tick; }
DWORD ntohl(DWORD ip) { return ip; }

@PROTOCOLO@

struct CNtlPacket {
    WORD size;
    BYTE data[sizeof(PositionSnapshotResponse)]{};
    explicit CNtlPacket(WORD len) : size(len) {}
    WORD GetPacketDataSize() { return size; }
    void SetPacketLen(WORD len) { size = len; }
    BYTE* GetPacketData() { return data; }
};
struct CClientSession;
template<class T> struct TPacketEventObj {
    TPacketEventObj(T*, void (T::*)(CNtlPacket*), unsigned, CNtlPacket*, unsigned) {}
};
struct GameQueue {
    int total = 0;
    template<class T> void PostClientPacketEvent(T* event) { ++total; delete event; }
} queue;
auto* g_pGameProcessor = &queue;

struct App {
    CClientSession* session = nullptr;
    int total = 0;
    PositionSnapshotResponse last{};
    void SendTo(CClientSession* to, CNtlPacket* p) {
        assert(p->size == sizeof(last));
        memcpy(&last, p->data, sizeof(last));
        session = to;
        ++total;
    }
} app;
auto* g_pApp = &app;

struct V { float x, y, z; };
struct CPlayer {
    CClientSession* session = nullptr;
    V pos{53.75f, -24.25f, 83.5f}, dir{0.5f, 0.0f, -0.5f};
    bool initialized = true, logged_out = false, leaving = false, world = true;
    bool collision = true, finished = true;
    BYTE state = CHARSTATE_DESTMOVE;
    auto GetClientSession() { return session; }
    auto IsInitialized() { return initialized; }
    auto IsLoggedOut() { return logged_out; }
    auto IsLeaving() { return leaving; }
    auto GetCurWorld() { return world; }
    const auto& GetCurLoc() { return pos; }
    const auto& GetCurDir() { return dir; }
    auto GetCharStateID() { return state; }
    DWORD GetID() { return 9876; }
    DWORD GetWorldID() { return 456; }
    DWORD GetWorldTblidx() { return 123; }
    auto GetCollision() { return collision; }
    auto IsMoveComplete() { return finished; }
};
struct Address { DWORD ip = 0x7f000001; DWORD GetAddr() { return ip; } };
struct sNTLPACKETHEADER { WORD wOpCode; };
struct CClientSession {
    std::atomic<ULONGLONG> m_nextPositionSnapshot{0};
    CPlayer* cPlayer = nullptr;
    Address address;
    BYTE userState = NTL_USER_STATE_IN_GAME;
    auto& GetRemoteAddr() { return address; }
    unsigned GetHandle() { return 88; }
    unsigned GetUniqueHandle() { return 432; }
    BYTE GetUserState() { return userState; }
    int dispatch(CNtlPacket* pPacket) {
        auto* pHeader = reinterpret_cast<sNTLPACKETHEADER*>(pPacket->data);
        @DESPACHO@
        return 5;
    }
    void RecvSerializedPacket(CNtlPacket* packet) {
        const auto opcode = reinterpret_cast<PositionSnapshotRequest*>(packet->data)->opcode;
        @RESPOSTA@
    }
};

int main() {
    static_assert(offsetof(PositionSnapshotResponse, nonce) == 2);
    static_assert(offsetof(PositionSnapshotResponse, state) == 18);
    static_assert(offsetof(PositionSnapshotResponse, x) == 21);
    static_assert(offsetof(PositionSnapshotResponse, dx) == 33);
    CClientSession s, other;
    CPlayer player;
    player.session = &s;
    CNtlPacket req(sizeof(PositionSnapshotRequest));
    PositionSnapshotRequest data{UG_POSITION_SNAPSHOT, 0x873b5331};
    memcpy(req.data, &data, sizeof(data));

    s.address.ip = 0xc0a80001;
    assert(s.dispatch(&req) == NTL_SUCCESS && queue.total == 0);
    s.address.ip = 0x7f000001;
    --req.size;
    s.dispatch(&req);
    assert(queue.total == 0);
    ++req.size;
    s.dispatch(&req);
    s.dispatch(&req);
    other.dispatch(&req);
    assert(queue.total == 2);
    tick += POSITION_SNAPSHOT_INTERVAL_MS - 1;
    s.dispatch(&req);
    assert(queue.total == 2);
    ++tick;
    s.dispatch(&req);
    assert(queue.total == 3);

    s.RecvSerializedPacket(&req);
    s.cPlayer = &player;
    s.userState = 0;
    s.RecvSerializedPacket(&req);
    s.userState = NTL_USER_STATE_IN_GAME;
    other.cPlayer = &player;
    other.RecvSerializedPacket(&req);
    player.leaving = true;
    s.RecvSerializedPacket(&req);
    player.leaving = false;
    player.world = false;
    s.RecvSerializedPacket(&req);
    player.world = true;
    player.initialized = false;
    s.RecvSerializedPacket(&req);
    player.initialized = true;
    player.logged_out = true;
    s.RecvSerializedPacket(&req);
    player.logged_out = false;
    s.address.ip = 0xc0a80001;
    s.RecvSerializedPacket(&req);
    s.address.ip = 0x7f000001;
    --req.size;
    s.RecvSerializedPacket(&req);
    ++req.size;
    assert(app.total == 0);

    s.RecvSerializedPacket(&req);
    assert(app.total == 1 && app.session == &s);
    assert(app.last.opcode == GU_POSITION_SNAPSHOT && app.last.nonce == data.nonce);
    assert(app.last.handle == player.GetID());
    assert(app.last.worldId == player.GetWorldID() && app.last.worldTable == player.GetWorldTblidx());
    assert(app.last.state == CHARSTATE_DESTMOVE && app.last.collision == 1 && app.last.movementComplete == 1);
    assert(app.last.x == player.pos.x && app.last.y == player.pos.y && app.last.z == player.pos.z);
    assert(app.last.dx == player.dir.x && app.last.dy == player.dir.y && app.last.dz == player.dir.z);
    player.state = 1;
    s.RecvSerializedPacket(&req);
    assert(app.total == 2 && app.last.movementComplete == 0);
    assert(player.state == 1 && player.finished && player.pos.x == 53.75f);
    puts("OK: tamanho, offsets, loopback, limite por sessao, vinculo, postura e amostra");
}
'''


if __name__ == "__main__":
    main()
