"""
【这个文件是干什么的】执行引擎 —— 把数据库里的一条用例，变成一次真实的 HTTP 请求，并给出结论。

这是整个平台从"记录工具"变成"测试工具"的分水岭：
    之前：用例只是躺在表里的几行字
    之后：能真的发出去、拿回响应、判断过没过

【为什么把它单独放一个文件】
    执行逻辑只依赖两样东西：Case 对象（要用它的字段）、httpx（发请求）。
    它**不碰数据库、不依赖 FastAPI、不需要服务在跑**。
    这种"纯函数"设计的好处是：可以脱离整个项目单独测（本文件末尾就有自测入口）。

【它的输入输出】
    输入：一个 Case 对象（models.py 里那个表模型）
    输出：一个 dict，包含通过与否、实际状态码、耗时、响应预览、失败原因

【设计上的几个取舍，看代码时会遇到】
    1. 超时必须设。不设的话被测服务一旦不响应，执行器会永远挂着。
    2. 响应体要截断再存。一个接口返回 50MB 的时候，不能把它整个塞进数据库。
    3. 所有网络异常都要接住。连接失败、超时、DNS 错，都不能让接口直接 500。
    4. 断言只做两条：状态码 + 关键字包含。
       够用，而且清楚。以后要加"响应时间小于 X 毫秒"、"JSON 某字段等于某值"，
       都往 _check 那段里加。
"""

import json
import time
from typing import Any

# httpx：现代化的 HTTP 客户端，API 和 requests 很像，但支持同步/异步两种模式。
# 为什么不用 requests？因为后面第 3 阶段要把执行做成异步批量跑，
# httpx 能无缝切过去，requests 不能。
import httpx

from .models import Case


# ========== 常量 ==========
# 单次执行的超时时间（秒）。
# 10 秒是经验值：正常接口 1 秒内就该返回，超过 10 秒基本可以判定为异常。
# 注意这是"整个请求"的超时，不是连接超时。
DEFAULT_TIMEOUT = 10.0

# 响应体最多保留多少字符再写进结果。
# 2KB 足够看清返回结构，又不至于把数据库撑爆。
MAX_BODY_LENGTH = 2000


# ========== 内部工具函数（下划线开头表示"只在本模块用"）==========
def _parse_headers(raw: str) -> dict[str, str]:
    """
    把用例里存的 headers（一段 JSON 字符串）转成 dict。

    为什么不直接 json.loads？
        因为这里不能信任输入。用户在界面上手写 headers，
        少个引号、多个逗号是常态。解析失败就直接当没传，
        不要让一个格式问题把整次执行搞崩 —— 这是执行器的第一原则：
        **永远返回结果，永远不抛异常给上层。**

    返回值统一转成 str：HTTP 头只能是字符串，
    用户写 {"X-Retry": 3} 这种数字值时，转一下才不会报错。
    """
    if not raw or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


def _parse_body(raw: str, method: str) -> Any:
    """
    决定请求体怎么发。

    三种情况：
        GET / DELETE / HEAD → 这些方法按语义不带 body，直接忽略
        内容是合法 JSON     → 返回 dict/list，后面用 json= 发（httpx 会自动加
                              Content-Type: application/json）
        内容不是 JSON       → 当纯文本返回，后面用 content= 发

    为什么不用一个统一的 "body 字符串" 就完事？
        因为很多接口只认 application/json，用 text 发过去会 415。
        "能解析成 JSON 就按 JSON 发"，是更贴合真实场景的默认行为。
    """
    if method in ("GET", "DELETE", "HEAD"):
        return None
    if not raw or not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def _build_url(url: str, base_url: str | None) -> str:
    """
    把用例里的 url 拼成最终地址。三种情况：

        1. 完整地址（https://...）→ 原样使用，环境对它不生效
           好处：某条用例想固定打一个外部接口时，不受环境影响
        2. 含 {base_url} 占位   → 把占位替换成环境地址
           这是最初设计预留的写法，保留兼容
        3. 相对路径（/login）   → 环境地址 + 路径
           最常见的情况。没有环境时原样返回，
           httpx 会报"缺协议"，这个错误会如实写进执行记录
    """
    url = (url or "").strip()
    if url.startswith(("http://", "https://")):
        return url

    if "{base_url}" in url:
        if not base_url:
            return url          # 没环境就原样，让 httpx 报错，错误会进记录
        return url.replace("{base_url}", base_url.rstrip("/"))

    if base_url:
        # 两侧斜杠各去一个，避免拼出 http://host//login 这种双斜杠
        return base_url.rstrip("/") + "/" + url.lstrip("/")

    return url


def execute_case(
    case: Case,
    base_url: str | None = None,
    common_headers: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """
    执行一条用例，返回结果字典。

    参数：
        case           ：models.Case 的实例（或任何有相同属性的对象，方便测试时造假数据）
        base_url       ：环境根地址。用例 url 是相对路径时用它拼；完整地址时它不生效
        common_headers ：环境公共请求头 JSON，用例自己的 headers 会覆盖同名项
        timeout        ：本次执行允许的最长等待秒数

    返回的字典结构（后面存 executions 表时，字段基本一一对应）：
        {
            "case_id"        : 1,
            "passed"         : True / False,
            "expected_status": 200,
            "actual_status"  : 200 / None,
            "elapsed_ms"     : 135,
            "response_body"  : "响应内容前 2000 字",
            "error"          : None / "TimeoutException" 等异常类名,
            "reason"         : "全部断言通过" / "状态码不符：期望 200，实际 404"
        }

    重要约定：
        无论发出什么情况（连不上、超时、URL 写错），这个函数**一定会 return**，
        不会抛异常。因为调用它的接口层只想拿到一个结果去存库，
        不想为了异常再写一遍 try/except。
    """

    # ---------- 1. 从用例里准备请求参数 ----------
    method = (case.method or "GET").upper()      # 统一转大写，避免 "get"/"Get" 混用

    # 请求头是"两层合并"：环境公共头打底，用例自己的头覆盖上来。
    # update 的顺序决定优先级 —— 后更新的赢，所以用例的放在后面。
    headers = _parse_headers(common_headers)
    headers.update(_parse_headers(case.headers))

    body = _parse_body(case.body, method)

    # URL 同样分两层：相对路径由环境补域名，完整地址则环境不生效
    url = _build_url(case.url, base_url)

    # 默认补一个 User-Agent。某些服务会拒绝没有 UA 的请求，
    # 补上能减少"莫名其妙 403"的情况。
    # setdefault 的意思是"用户没写才补，写了就用用户的"。
    headers.setdefault("User-Agent", "CaseHub/0.1")

    # ---------- 2. 先备好结果骨架 ----------
    # 为什么先建好再填？因为后面每个 except 分支只需要改其中几个字段，
    # 不用重复写整个 dict，也保证返回值结构永远一致。
    started = time.perf_counter()   # 高精度计时器，比 time.time() 更适合测耗时
    result: dict[str, Any] = {
        "case_id": getattr(case, "id", None),
        "passed": False,
        "expected_status": case.expected_status,
        "actual_status": None,
        "elapsed_ms": 0,
        "response_body": "",
        "error": None,
        "reason": "",
    }

    try:
        # ---------- 3. 发请求 ----------
        # 组装 kwargs 而不是写死 json=/content=，
        # 因为这两个参数不能同时有值，必须二选一。
        request_kwargs: dict[str, Any] = {
            "method": method,
            "url": url,
            "headers": headers,
        }
        if isinstance(body, (dict, list)):
            request_kwargs["json"] = body
        elif isinstance(body, str) and body:
            request_kwargs["content"] = body

        # with 语句保证连接用完就关，不留垃圾连接。
        # follow_redirects=True：跟随 301/302 跳转，否则很多接口会被误判为失败。
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            response = client.request(**request_kwargs)

        # ---------- 4. 计时、取响应 ----------
        elapsed = int((time.perf_counter() - started) * 1000)   # 秒 → 毫秒
        text = response.text or ""

        result["elapsed_ms"] = elapsed
        result["actual_status"] = response.status_code
        result["response_body"] = text[:MAX_BODY_LENGTH]   # 截断，防止超大响应

        # ---------- 5. 断言 ----------
        # 目前两条：状态码对不对、响应里有没有那段关键字。
        # 以后要加断言（比如校验 JSON 字段、校验响应头），就续在这个列表后面。
        problems: list[str] = []

        if response.status_code != case.expected_status:
            problems.append(
                f"状态码不符：期望 {case.expected_status}，实际 {response.status_code}"
            )

        # expected_body 为空表示"不校验响应体"，跳过这一条。
        # 用 in 判断包含关系，而不是 == 全等 —— 因为响应里常带时间戳、随机 id，
        # 全等几乎不可能通过，包含才是实用做法。
        if case.expected_body and case.expected_body not in text:
            problems.append(f"响应体不含关键字：{case.expected_body!r}")

        # ---------- 6. 下结论 ----------
        if problems:
            result["reason"] = "；".join(problems)
        else:
            result["passed"] = True
            result["reason"] = "全部断言通过"

    # ---------- 7. 异常兜底 ----------
    # 注意每个 except 都要更新 elapsed_ms：即使失败，耗时也是有效信息。
    except httpx.TimeoutException:
        result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        result["error"] = "TimeoutException"
        result["reason"] = f"请求超过 {timeout} 秒未响应"

    except httpx.HTTPError as exc:
        # HTTPError 是 httpx 所有网络层异常的父类：
        # 连不上（ConnectError）、DNS 解析失败、协议错误，都归到这一类。
        result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        result["error"] = exc.__class__.__name__
        result["reason"] = f"请求失败：{exc}"

    except Exception as exc:
        # 最后一道网。理论上走不到这里，但只要走到，也不能让接口挂掉。
        # （比如用户 heades 里写了 httpx 不认的东西、url 是空字符串等）
        result["elapsed_ms"] = int((time.perf_counter() - started) * 1000)
        result["error"] = exc.__class__.__name__
        result["reason"] = f"执行异常：{exc}"

    return result


# ========== 自测入口 ==========
# 直接在项目根目录跑：
#     .venv\Scripts\python.exe -m app.runner
#
# 它不连数据库、不依赖服务，只用一个"假用例"验证执行器本体的逻辑。
# 这是纯函数设计带来的好处 —— 可以脱离一切上下文单独跑。
if __name__ == "__main__":
    from types import SimpleNamespace   # 用它伪造一个 Case，不需要真从库里查

    fake_case = SimpleNamespace(
        id=1,
        method="GET",
        url="https://httpbin.org/get?id=1",
        headers="{}",
        body="",
        expected_status=200,
        expected_body="",
    )
    outcome = execute_case(fake_case)
    print(json.dumps(outcome, ensure_ascii=False, indent=2))
