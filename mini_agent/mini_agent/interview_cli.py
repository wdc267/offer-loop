"""面试任务的显式本地命令，不进入普通聊天历史。"""

import json
import shlex

from .interview_search import configured_search

from .interview import EvidenceInsufficient, InterviewGenerator, InterviewValidationError, demo_interview_model
from .interview_tasks import InterviewRunner, InterviewStore
from .knowledge import KnowledgeStore


def handle_interview_command(query, workspace, knowledge_path, *, model_factory=None,
                             context_chars=50000, confirm=input, web_search_factory=configured_search):
    """分发创建、恢复、查看和列举面试任务。

    参数：
        query: 用户的 /interview 命令，路径可使用双引号。
        workspace: 简历和 JD 工作区。
        knowledge_path: 宿主明确授权的资料文件或目录。
        model_factory: 无工具模型工厂；None 使用标明离线演示的固定模板。
        context_chars: 包含全部必要证据的请求预算。
        confirm: 保存报告前的确认函数。
        web_search_factory: 真实生成时初始化的可选网络搜索工厂；离线不调用。
    返回值：
        任务状态、草稿或无正文的明确错误。
    """
    try:
        parts = shlex.split(query)
        store = InterviewStore(workspace)
        if parts == ["/interview", "list"]:
            rows = []
            for task_id in store.list_ids():
                try:
                    rows.append(f"{task_id} {store.load(task_id)['status']}")
                except (ValueError, OSError):
                    rows.append(f"{task_id} 检查点不可用")
            return "\n".join(rows) or "没有本地面试任务。"
        if len(parts) == 3 and parts[1] == "show":
            task = store.load(parts[2])
            return task["draft"] or "暂无面试题。"
        if len(parts) == 3 and parts[1] == "details":
            task = store.load(parts[2])
            return json.dumps({"id": task["id"], "status": task["status"], "error": task["error"],
                               "evidence": task["evidence"],
                               "audit": task.get("audit", {"references": [], "notes": ["旧任务无参考详情。"]})},
                              ensure_ascii=False, indent=2)
        if len(parts) == 4 and parts[1] == "start":
            task = store.create(parts[2], parts[3])
        elif len(parts) == 3 and parts[1] == "resume":
            task = store.load(parts[2])
        else:
            return "用法：/interview start <简历> <JD> | list | show <id> | details <id> | resume <id>"

        def generate(current):
            """仅在确需生成时初始化模型和解析资料。

            参数：
                current: 已校验的面试任务。
            返回值：
                报告与来源证据。
            """
            try:
                if model_factory is not None:
                    print("简历、JD 和相关背景将发送至模型；联网搜索仅发送白名单技术关键词。")
                model = None

                def invoke(messages):
                    """延迟初始化模型，让初始化或调用失败进入本地兜底。

                    参数：
                        messages: 当前无工具请求。
                    返回值：
                        模型响应。
                    """
                    nonlocal model
                    if model is None:
                        model = model_factory() if model_factory is not None else demo_interview_model
                    return model(messages)

                try:
                    search = web_search_factory() if model_factory is not None else None
                except Exception:
                    search = None
                return InterviewGenerator(workspace, KnowledgeStore(knowledge_path), invoke,
                                          context_chars=context_chars, web_search=search)(current)
            except EvidenceInsufficient:
                print("面试任务未生成有效考点或题目，未保存。")
                raise
            except InterviewValidationError as exc:
                print(f"面试生成校验失败：{exc}；未保存报告。")
                raise
            except Exception:
                # 不展示未知异常正文；不捕获中断，也不吞掉 Runner 的持久化错误。
                print("面试生成失败：资料读取、模型配置或端点调用不可用；未保存报告。")
                raise ValueError("资料或模型生成不可用") from None

        task = InterviewRunner(store, generate, confirm=confirm, knowledge_root=knowledge_path).run(task["id"])
        if task["status"] == "completed":
            return "面试题已保存。"
        if task["status"] == "denied":
            return "未保存；可用 /interview list 查看并恢复草稿。"
        return f"面试任务 {task['status']}：{task['error']}；详情见 /interview details {task['id']}"
    except (ValueError, OSError, RuntimeError):
        return "面试任务停止：输入、资料、预算、模型结果或检查点不可用；请检查配置和任务状态，未自动重放。"
