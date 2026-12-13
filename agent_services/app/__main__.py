from .providers import FakeProvider
from .registry import Agents


def main() -> None:
    provider = FakeProvider("Пятница предложена, срок не утверждён.")
    result = Agents(provider).run("analyst", dialogue=["Предлагаю пятницу", "Пока не утверждаем"])
    print(result.text)


if __name__ == "__main__":
    main()
