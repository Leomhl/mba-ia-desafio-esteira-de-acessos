"""Sobe a API de verdade, na porta 8000, trocando só o Gemini pelo dublê. Uso exclusivo dos testes."""

from esteira.api import servir
from esteira.config import Config
from testes_esteira.duble import ModeloDuble

if __name__ == "__main__":
    servir(ModeloDuble(), Config())
