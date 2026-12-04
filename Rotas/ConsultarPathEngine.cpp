#define NOMINMAX
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include "i_pathengine.h"

#include <algorithm>
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace fs = std::filesystem;

namespace {
constexpr double Escala = 100.0;
constexpr double AmostraMetros = 3.0;
constexpr size_t MaxAmostras = 4096;
constexpr const char* Protocolo = "pathengine-pipe-1";

struct ErrosPathEngine final : iErrorHandler {
    eAction handle(const char* tipo, const char* descricao, const char* const*) override {
        std::cerr << tipo << ": " << descricao << '\n';
        return CONTINUE;
    }
};

struct Coordenada {
    double x, y, z;
};

struct Resultado {
    const char* estado;
    std::vector<cPosition> pontos;
};

tSigned32 unidade(double metros) {
    if (!std::isfinite(metros) || std::abs(metros) > 18000.0)
        throw std::runtime_error("coordenada invalida");
    return static_cast<tSigned32>(std::round(metros * Escala));
}

std::vector<char> ler(const fs::path& arquivo) {
    const auto tamanho = fs::file_size(arquivo);
    if (!tamanho || tamanho > 64 * 1024 * 1024)
        throw std::runtime_error("tamanho invalido do recurso");
    std::ifstream entrada(arquivo, std::ios::binary);
    std::vector<char> dados(static_cast<size_t>(tamanho));
    if (!entrada.read(dados.data(), static_cast<std::streamsize>(tamanho)))
        throw std::runtime_error("recurso da malha nao lido");
    return dados;
}

cPosition projetar(const iMesh& malha, Coordenada p, double margemY) {
    const tSigned32 xyz[] = {unidade(p.x), unidade(p.z), unidade(p.y)};
    return malha.positionNear3DPoint(xyz, 60, unidade(margemY));
}

class Terreno {
public:
    Terreno(const fs::path& dll, const fs::path& pasta, const std::wstring& grupo, tSigned32 raio)
        : prefixo(pasta / (grupo + L"_" + std::to_wstring(raio))) {
        if (raio < 1 || raio > 500)
            throw std::runtime_error("raio invalido");
        modulo = LoadLibraryExW(dll.c_str(), nullptr,
            LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
        if (!modulo)
            throw std::runtime_error("nao foi possivel carregar o PathEngine x64 local");
        using ObterMotor = iPathEngine* (__stdcall*)(iErrorHandler*);
        const auto abrir = reinterpret_cast<ObterMotor>(GetProcAddress(modulo, MAKEINTRESOURCEA(1)));
        motor = abrir ? abrir(&erros) : nullptr;
        if (!motor || motor->getInterfaceMajorVersion() != PATHENGINE_INTERFACE_MAJOR_VERSION ||
            motor->getInterfaceMinorVersion() < PATHENGINE_INTERFACE_MINOR_VERSION)
            throw std::runtime_error("interface PathEngine incompativel");
        motor->setErrorHandler(&erros);

        const tSigned32 vertices[] = {raio, 0, 0, -raio, -raio, 0, 0, raio};
        forma = motor->newShape(4, vertices);
        const auto bruto = ler(pasta / (grupo + L".mf"));
        malha = motor->loadMeshFromBuffer("tok", bruto.data(), static_cast<tUnsigned32>(bruto.size()), nullptr);
        if (!forma || !malha)
            throw std::runtime_error("forma ou malha rejeitada");

        const auto colisao = ler(prefixo.wstring() + L".cf");
        if (!motor->collisionPreprocessVersionIsCompatible(colisao.data(), static_cast<tUnsigned32>(colisao.size())))
            throw std::runtime_error("preprocessamento de colisao incompativel");
        malha->loadCollisionPreprocessFor(forma, colisao.data(), static_cast<tUnsigned32>(colisao.size()));
        if (!malha->shapeCanCollide(forma))
            throw std::runtime_error("colisao da forma indisponivel");
    }

    ~Terreno() {
        motor->deleteAllObjects();
        FreeLibrary(modulo);
    }

    Resultado consultar(const std::string& modo, Coordenada origem, Coordenada destino, double margemY) {
        if (modo != "rota" && modo != "linha")
            throw std::runtime_error("modo invalido");
        if (!std::isfinite(margemY) || margemY < 0.1 || margemY > 500)
            throw std::runtime_error("margem vertical invalida");
        const auto inicio = projetar(*malha, origem, 2.5);
        const auto fim = projetar(*malha, destino, margemY);
        if (inicio.cell < 0 || fim.cell < 0)
            return {inicio.cell < 0 ? "origem_fora_da_malha" : "destino_fora_da_malha", {}};
        if (modo == "linha") {
            if (malha->testLineCollision(forma, nullptr, inicio, fim))
                return {"colisao_estatica", {}};
            return {"ok", {inicio, fim}};
        }
        carregar_busca();
        const auto destruir = [](iPath* p) { p->destroy(); };
        std::unique_ptr<iPath, decltype(destruir)> rota(malha->findShortestPath(forma, nullptr, inicio, fim), destruir);
        if (!rota || !rota->size())
            return {"sem_rota_na_malha", {}};
        return {"ok", amostrar(*rota)};
    }

    void imprimir(const Resultado& resultado, bool fluxo) const {
        std::cout << resultado.estado;
        if (fluxo)
            std::cout << ' ' << resultado.pontos.size();
        std::cout << '\n';
        if (fluxo || resultado.pontos.size() > 2)
            std::cout << std::fixed << std::setprecision(3);
        for (const auto& p : resultado.pontos)
            std::cout << p.x / Escala << ' ' << malha->heightAtPositionF(p) / Escala << ' ' << p.y / Escala << '\n';
        std::cout << std::flush;
    }

private:
    void carregar_busca() {
        if (buscaPronta)
            return;
        const auto caminho = ler(prefixo.wstring() + L".pf");
        if (!motor->pathfindPreprocessVersionIsCompatible(caminho.data(), static_cast<tUnsigned32>(caminho.size())))
            throw std::runtime_error("preprocessamento de trajeto incompativel");
        malha->loadPathfindPreprocessFor(forma, caminho.data(), static_cast<tUnsigned32>(caminho.size()));
        if (!malha->shapeCanPathfind(forma))
            throw std::runtime_error("busca para a forma indisponivel");
        buscaPronta = true;
    }

    // As amostras mantêm a altura real entre os vértices do caminho.
    std::vector<cPosition> amostrar(const iPath& rota) const {
        std::vector<cPosition> pontos{rota.position(0)};
        for (tSigned32 i = 1; i < rota.size(); ++i) {
            const auto inicio = rota.position(i - 1);
            const auto fim = rota.position(i);
            const auto distancia = std::hypot(static_cast<double>(fim.x - inicio.x), static_cast<double>(fim.y - inicio.y));
            const auto partes = static_cast<unsigned>(std::ceil(distancia / (Escala * AmostraMetros)));
            if (pontos.size() + std::max(1u, partes) > MaxAmostras)
                throw std::runtime_error("trajeto excede o limite de amostras");
            for (unsigned parte = 1; parte < partes; ++parte) {
                const auto fracao = static_cast<double>(parte) / partes;
                cPosition amostra;
                amostra.x = inicio.x + static_cast<tSigned32>(std::round((fim.x - inicio.x) * fracao));
                amostra.y = inicio.y + static_cast<tSigned32>(std::round((fim.y - inicio.y) * fracao));
                amostra.cell = malha->getCellForEndOfLine(inicio, amostra.x, amostra.y);
                if (amostra.cell < 0)
                    throw std::runtime_error("altura de trecho da malha indisponivel");
                pontos.push_back(amostra);
            }
            pontos.push_back(fim);
        }
        return pontos;
    }

    fs::path prefixo;
    ErrosPathEngine erros;
    HMODULE modulo = nullptr;
    iPathEngine* motor = nullptr;
    iShape* forma = nullptr;
    iMesh* malha = nullptr;
    bool buscaPronta = false;
};

int consultar(int argc, wchar_t** argv) {
    if (argc == 2 && std::wstring(argv[1]) == L"--protocolo") {
        std::cout << Protocolo << '\n';
        return 0;
    }
    const bool fluxo = argc == 6 && std::wstring(argv[5]) == L"--pipe";
    if (!fluxo && argc != 13)
        throw std::runtime_error("uso: dll malha grupo raio rota|linha X Y Z X Y Z margemY");
    Terreno terreno(fs::absolute(argv[1]), argv[2], std::to_wstring(std::stoul(argv[3])), std::stol(argv[4]));
    if (!fluxo) {
        const std::wstring modo = argv[5];
        if (modo != L"rota" && modo != L"linha")
            throw std::runtime_error("modo invalido");
        const Coordenada origem{std::stod(argv[6]), std::stod(argv[7]), std::stod(argv[8])};
        const Coordenada destino{std::stod(argv[9]), std::stod(argv[10]), std::stod(argv[11])};
        if (modo == L"rota")
            std::cout << std::fixed << std::setprecision(3);
        terreno.imprimir(terreno.consultar(modo == L"rota" ? "rota" : "linha", origem, destino, std::stod(argv[12])), false);
        return 0;
    }

    std::cout << Protocolo << std::endl;
    for (std::string pedido; std::getline(std::cin, pedido);) {
        std::istringstream entrada(pedido);
        Coordenada origem{}, destino{};
        double margemY;
        std::string modo, sobra;
        if (!(entrada >> modo >> origem.x >> origem.y >> origem.z >> destino.x >> destino.y >> destino.z >> margemY) ||
            (entrada >> sobra)) {
            std::cout << "erro pedido invalido" << std::endl;
            continue;
        }
        try {
            terreno.imprimir(terreno.consultar(modo, origem, destino, margemY), true);
        } catch (const std::exception& erro) {
            std::cout << "erro " << erro.what() << std::endl;
            return 2;
        }
    }
    return 0;
}
}

int wmain(int argc, wchar_t** argv) {
    try {
        return consultar(argc, argv);
    } catch (const std::exception& erro) {
        std::cerr << erro.what() << '\n';
        return 2;
    }
}
