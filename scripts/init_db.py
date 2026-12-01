from app.db import Base, create_all


def main() -> None:
    create_all()
    names = sorted(Base.metadata.tables)
    print("Created/verified tables: " + ", ".join(names))


if __name__ == "__main__":
    main()
