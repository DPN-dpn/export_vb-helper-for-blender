import re


def parse_ini(text):
    """텍스트 블록 또는 일반 문자열을 섹션 단위로 파싱: (order, {name: lines}) 반환"""
    if hasattr(text, "lines"):
        raw_lines = [l.body for l in text.lines]
    else:
        raw_lines = text.splitlines(True)

    sections = {}
    order = []
    cur_name = None
    cur_lines = []

    for raw in raw_lines:
        line = raw.strip()
        if not line:
            continue
        m = re.match(r"^\[(.+?)\]$", line)
        if m:
            if cur_name is not None:
                # 중복 섹션이면 첫 번째 섹션을 우선, 이후 섹션은 무시
                if cur_name not in sections:
                    sections[cur_name] = cur_lines
            cur_name = m.group(1)
            # 중복 섹션명은 order에 한 번만 추가
            if cur_name not in sections:
                order.append(cur_name)
                cur_lines = []
            else:
                cur_name = None  # 이미 존재하는 섹션 → 이하 내용 무시
                cur_lines = []
            continue
        if cur_name is None:
            continue
        cur_lines.append(line)

    if cur_name is not None and cur_name not in sections:
        sections[cur_name] = cur_lines

    return order, sections

def parse_defunctionalized_ini(text):
    """
    parse_ini의 파생함수.
    반환: (order, sections) 형태로, sections는 'run = ...' 구문이 재귀적으로 인라인 전개된 형태로 반환됨.

    동작:
      - 각 섹션의 'run = X' 줄에서 X가 같은 파일 내 정의된 섹션이면(대소문자 무시),
        해당 줄을 X 섹션의 전개된 내용으로 재귀적으로 인라인 대체하고 X 섹션은 order에서 제거.
      - 중첩 호출(A -> run = B -> run = C)도 끝까지 전개.
      - 순환 참조(A -> B -> A 등)가 감지되면 무한 재귀를 방지하기 위해 해당 'run = X' 줄을 유지하고
        참조 대상 섹션도 order에서 보존.
      - X가 정의된 섹션이 아니면 'run = X' 줄을 그대로 유지.
    """
    order, sections = parse_ini(text)

    # 대소문자 무시 섹션명 조회 테이블
    section_key_map = {k.lower(): k for k in sections}
    run_re = re.compile(r"^\s*run\s*=\s*(.+)$", re.IGNORECASE)

    inlined = set()       # 인라인으로 흡수된 섹션명
    kept_targets = set()  # 순환 참조로 인해 run = X가 남아 보존해야 하는 섹션명
    memo = {}             # 순환 없이 완전히 전개된 섹션 캐시

    def _expand(sec_name, call_stack):
        if sec_name in memo:
            return memo[sec_name], False

        new_lines = []
        hit_cycle = False

        for line in sections.get(sec_name, []):
            m = run_re.match(line)
            if m:
                raw_target = m.group(1).strip()
                target = re.split(r";|#", raw_target)[0].strip().strip('"').strip("'")
                target_key = section_key_map.get(target.lower())
                if target_key is not None:
                    if target_key in call_stack:
                        # 순환 참조 감지: 무한 재귀 방지 및 참조 대상 보존
                        hit_cycle = True
                        kept_targets.add(target_key)
                        new_lines.append(line)
                        continue
                    inlined.add(target_key)
                    expanded_lines, sub_cycle = _expand(
                        target_key, call_stack | {target_key}
                    )
                    if sub_cycle:
                        hit_cycle = True
                    new_lines.extend(expanded_lines)
                    continue  # run = X 줄 자체는 제거
            new_lines.append(line)

        if not hit_cycle:
            memo[sec_name] = new_lines
        return new_lines, hit_cycle

    result_sections = {}
    for name in order:
        expanded, _ = _expand(name, {name})
        result_sections[name] = expanded

    # 인라인으로 흡수된 섹션은 order에서 제거 (단, 순환 참조로 보존이 필요한 섹션 제외)
    result_order = [n for n in order if (n not in inlined) or (n in kept_targets)]

    return result_order, result_sections


def unparse_ini(order, sections=None) -> str:
    """
    parse_ini의 역함수.
    사용법:
      - unparse_ini((order, sections))
      - unparse_ini(order, sections)
    반환: INI 파일 내용 (문자열, 각 라인은 '\\n'으로 끝남)
    """
    # flexible input: single tuple거나 (order, sections) 형태 또는 두 인자 형태 지원
    if sections is None:
        try:
            order, sections = order
        except Exception as e:
            raise TypeError(
                "unparse_ini은 (order, sections) 튜플 또는 order, sections 두 인자를 받습니다"
            ) from e

    if order is None:
        order = list(sections.keys())

    out_lines = []
    for sec in order:
        if sec not in sections:
            continue
        out_lines.append(f"[{sec}]")
        for ln in sections.get(sec, []):
            if ln is None:
                continue
            s = str(ln).rstrip("\r\n")
            out_lines.append(s)

    return ("\n".join(out_lines) + "\n") if out_lines else ""
