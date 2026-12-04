#pragma once
#include <ws2tcpip.h>

namespace dbo_agente_net
{
inline bool HasLoopbackPeer(SOCKET socket)
{
    SOCKADDR_STORAGE address = {};
    int size = sizeof(address);
    if (socket == INVALID_SOCKET || getpeername(socket, reinterpret_cast<SOCKADDR*>(&address), &size) != 0)
        return false;
    if (address.ss_family == AF_INET && size >= sizeof(SOCKADDR_IN))
        return ntohl(reinterpret_cast<const SOCKADDR_IN&>(address).sin_addr.s_addr) == INADDR_LOOPBACK;
    if (address.ss_family == AF_INET6 && size >= sizeof(SOCKADDR_IN6))
        return IN6_IS_ADDR_LOOPBACK(&reinterpret_cast<const SOCKADDR_IN6&>(address).sin6_addr) != 0;
    return false;
}
}
