import pytest

from vagas_monitor.models import Job
from vagas_monitor.pipeline import dentro_do_escopo


def _cfg(aceita):
    return {"cidades": ["Cidade Base"], "_remoto": "nao", "_estados": ["Estado Teste"],
            "regiao": {"estados": ["ZZ"], "aceitar_sem_cidade": aceita}}


@pytest.mark.parametrize("local,aceita,esperado", [
    ("ZZ, BR", True, True), ("Estado Teste", True, True), ("ZZ, BR", False, False),
    ("Outra Cidade, ZZ, BR", True, False), ("", True, False),
])
def test_vaga_so_com_estado(local, aceita, esperado):
    job = Job(source="indeed", title="Analista", company="X", url="u", location=local)
    assert dentro_do_escopo(job, _cfg(aceita)) is esperado
