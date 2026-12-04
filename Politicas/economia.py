"""Indicadores derivados de observações ou operações confirmadas."""


def resumo_zeni(eventos, saldo_inicial, saldo_final, tempo_ativo_ms):
    categorias = {"coleta": 0, "venda": 0, "compra": 0, "outra_despesa": 0}
    vistos = set()
    for evento in eventos:
        categoria = evento.get("tipo")
        chave = evento.get("id")
        valor = evento.get("zeni")
        if (
            categoria in categorias and chave is not None and chave not in vistos
            and type(valor) is int and valor >= 0 and evento.get("confirmado") is True
        ):
            vistos.add(chave)
            categorias[categoria] += valor
    saldo_conhecido = all(type(saldo) is int and saldo >= 0 for saldo in (saldo_inicial, saldo_final))
    despesas = categorias["compra"] + categorias["outra_despesa"]
    liquido = categorias["coleta"] + categorias["venda"] - despesas
    horas = tempo_ativo_ms / 3_600_000 if type(tempo_ativo_ms) is int and tempo_ativo_ms > 0 else None
    return {
        "zeni_recolhido": categorias["coleta"],
        "vendas_confirmadas": categorias["venda"],
        "gastos_confirmados": despesas,
        "ganho_liquido": liquido,
        "ganho_liquido_por_hora": liquido / horas if horas else None,
        "variacao_sem_classificacao": saldo_final - saldo_inicial - liquido if saldo_conhecido else None,
    }
