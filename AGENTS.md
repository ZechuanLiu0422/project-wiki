# Project Wiki 技能源仓库

本仓库只开发、测试和分发一个技能，含搭建和知识维护两个模块。业务项目使用独立目录。不要在仓库根目录初始化工作区、登记自检、同步业务数据或写入项目知识。

## 修改位置

- 搭建流程、授权引导和连接验证放在 `skills/project-wiki/`。
- 新项目的工作规则、说明和知识库骨架放在 `skills/project-wiki/assets/workspace/`，默认配置放在 `skills/project-wiki/assets/sources.yaml`。模板只用占位符，不含个人资料、授权或真实项目内容。
- 知识校验、写回、同步和自检由同一技能的 `references/maintenance.md` 和 `scripts/` 维护。
- 根目录 `AGENTS.md` 只约束源码维护。`README.md` 面向安装者和维护者。直接编辑仓库内的源码，本机通过软链接使用同一份文件。

## 验证与分发

测试在临时项目中运行，隔离 `PW_HOME` 和 `CODEX_HOME`，使用模拟来源，避免触碰真实账号、登记表和后台计划。按改动范围运行以下测试，涉及两个模块的协作时两组都跑。

```sh
python3 -B skills/project-wiki/scripts/test_setup.py
python3 -B skills/project-wiki/scripts/test_local.py
```

安装入口为 `install.py`。需要分发时使用 `python3 -B package_skills.py` 按白名单生成本地压缩包。新增分发文件时同步更新白名单并核对包内路径。未经用户明确要求，不对外发布。
