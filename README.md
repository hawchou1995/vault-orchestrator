# Vault Orchestrator

用于 Obsidian 剪藏编译、会话归档和索引同步。技能入口为 [vault-orchestrator/SKILL.md](vault-orchestrator/SKILL.md)，当前版本 2.1.3。

## 使用

在 Magpie 资源库的技能页添加此仓库的 Git 地址，选择 vault-orchestrator 和目标客户端 PI-Desktop。私有仓库需要当前系统的 Git 能访问远端。也可让 Magpie 读取已检出的本地 Git 仓库。技能列表重载后，用 /skill:vault-orchestrator 编译知识库 或在技能列表中搜索 vault。短输入 /vault 能否直接执行取决于客户端的命令解析。

在本机加载独立配置，指定 VAULT_ROOT、VAULT_DB、PYTHON_BIN 和 BACKUP_ROOT。已有 KIT 时优先使用 KIT_DIR，否则把 SKILL_SCRIPTS 指向本技能的 scripts 目录。Python 环境需要 requests 和 sqlite-vec，向量服务默认使用本机 8765 端口。不同知识库使用独立的索引文件和队列目录。

## 更新

1. 在本仓库的 vault-orchestrator 目录修改源文件，提升 SKILL.md 的版本号。保留知识库配置、笔记、队列与凭据在仓库之外。
2. 在隔离库验证门禁、写盘、重复写入和检索。运行 git diff --check，确认暂存清单后提交并推送 main。
3. 在 Magpie 资源库更新此技能，或运行 magpie library skill update vault-orchestrator。核对登记的提交号、入口版本和编译结果。若使用本地 Git 源，先确保该源已快进到远端 main。

## 版本说明

2.1.3 基于 2.1.2 的九步编译流程。随包提供与 v6 套件配套的可移植索引客户端和队列脚本。修正队列状态查询参数，保留旧版第 6 节的升级流程摘要。部署指南及旧版全文仅保留在本机。
