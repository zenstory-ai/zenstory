"""Localized names and summaries for official skills across all 9 supported locales.

Official skill rows live in the database in Simplified Chinese and are matched by stored name so
ids, counters and user collections stay untouched. Only the name and description shown to readers
change; the instructions the model loads are not translated. Every locale table follows the live
catalog (20 published official skills) and must change in the same batch as any catalog change
(AGENTS.md); an official skill missing here falls back to its stored text.
"""

from core.i18n import canonical_language, is_zh_language

OFFICIAL_SKILL_EN: dict[str, tuple[str, str]] = {
    "续写正文": (
        "Continue the Draft",
        "Write long-form prose: a new chapter from the detailed outline, the next stretch after the last "
        "chapter, or an expanded passage or scene. It checks each character's state, earlier text, and any genre "
        "prose notes first, writes in natural paragraphs with clean dialogue and meaningful details, and checks "
        "its own work for AI tone afterwards. Use it when you ask to write chapter 5, keep going, expand this "
        "part, or write out a scene or a stretch of dialogue.",
    ),
    "世界观设定": (
        "Build the World",
        "Design or fill in your world: power and cultivation systems, special abilities, system or rebirth rules, "
        "factions and institutions, geography and history, and check the setting for contradictions and plot holes. "
        "Limits, resources, and costs make the setting serve characters' choices instead of piling up lore. Use it "
        "when you want to build a world, design a power system, or verify that the rules hold together.",
    ),
    "创建大纲": (
        "Create an Outline",
        "Plan the overall outline, volume outlines, and chapter-by-chapter outlines, linking goals, obstacles, the "
        "protagonist's choices, costs, and consequences into a clear causal chain, with antagonists who act in their "
        "own interest and twists the earlier text supports. It can draw on genre plot notes, plans only the span "
        "you ask for, and writes no prose. Use it when you need an outline, what happens next, how to pace a run "
        "of chapters, or stronger conflict and twists.",
    ),
    "创建角色": (
        "Create a Character",
        "Design or deepen characters (protagonists, supporting cast, villains, ensembles, and their relationships) "
        "and name people, factions, and places. It reads your existing setting and text first and preserves "
        "confirmed facts and each character's distinct voice. Use it when a character feels flat, side characters "
        "fade, everyone sounds the same, or you need names.",
    ),
    "润色修改": (
        "Polish Prose",
        "Refine the language without changing the plot: fix grammar and unclear references, trim wordiness and "
        "repeated explanations, improve flow and rhythm, align with the book's style, or apply specific edits you "
        "name. Use it when text reads awkwardly, runs long, or drifts from earlier chapters. For AI-sounding prose, "
        "use Remove AI Tone.",
    ),
    "节奏控制": (
        "Control Pacing",
        "Diagnose and adjust the speed, density, and tension of a chapter or passage: pinpoint where it drags, "
        "pads, stays flat, holds back too long, or underdelivers at the climax, then propose cutting, expanding, "
        "reordering, or adding breathing room. A diagnosis is a report only; files change only when you ask. Use "
        "it when pacing feels too slow, rushed, or tiring to read.",
    ),
    "钩子设计": (
        "Design Hooks",
        "Design hooks at chapter ends, chapter openings, or inside a passage that make readers want to keep going: "
        "pay off this chapter's result first, then grow the next tension out of it, matching the hook style to "
        "the chapter's mood and story stage. Quiet or literary endings don't get a forced cliffhanger. Use it when "
        "an ending falls flat, an opening doesn't grab, or you want stronger suspense.",
    ),
    "开头生成": (
        "Write an Opening",
        "Write, diagnose, or rewrite an opening: a novel's first chapter or opening three chapters, a short story's "
        "opening, or a short drama's first episode, with a title and blurb if you like. It starts from the "
        "story's promise and the character's immediate situation, without forcing a twist into the first lines. "
        "Use it when you need a first chapter, a stronger opening hook, or title and blurb ideas.",
    ),
    "短篇写作": (
        "Write a Short Story",
        "Take a short story from idea to finished draft: settle the emotional payoff and appeal readers should "
        "leave with, build the core structure and section outline, then write in batches with natural rhythm and "
        "concrete payoffs and review the result, saving each step to project files and waiting for your go-ahead. "
        "Use it when you want a short story, a submission piece, an outline for one, or a review of a finished draft.",
    ),
    "去AI味": (
        "Remove AI Tone",
        "Find and remove AI-sounding habits in your prose at three levels (story logic, narration, and language): "
        "stiff phrasing, hollow closing lines, mechanical action lists, filler props and scenery, outline-copying, "
        "and meta phrasing, while keeping genre conventions and honest emotion. Checking returns a report only; "
        "asking for edits makes targeted replacements. Works for novels, short stories, and short-drama scripts. "
        "Use it when text feels AI-written or formulaic, or when you paste an AI-detection report.",
    ),
    "章节审稿": (
        "Chapter Continuity Review",
        "Read-only editorial review of a chapter or passage: flags real problems rather than offering praise—"
        "checking out-of-character moments, continuity of timeline, injuries, props, and point of view, flatly "
        "copied outline beats, unearned twists, and AI-sounding prose. Each issue includes its location and a "
        "minimal fix; files change only when you ask. Use it to review a chapter, check continuity, or get an "
        "honest critique before moving on.",
    ),
    "短剧改编分析": (
        "Short-Drama Adaptation Analysis",
        "Evaluate a novel, web serial, old draft, or story world before adapting it into a short drama: rank the "
        "highest-impact moments for viewers, assess passage by passage what translates directly to screen, what "
        "needs a different visual device, and what only works on the page, define an adaptation plan (what to keep, "
        "rework, cut, or decide later), and compare openings for episode 1. Use it to test whether a story works "
        "as a short drama or identify its strongest hooks.",
    ),
    "短剧故事概要生成": (
        "Short-Drama Synopsis",
        "Develop an original or adapted short-drama story and synopsis: compare a few directions built around "
        "different premises, lock in the core conflict, why viewers root for the protagonist, and the limits and "
        "costs of any special ability or rebirth, then write a synopsis paced to your episode count with clear "
        "character tension. Use it when you need a synopsis, an overall outline, or several directions to choose from.",
    ),
    "短剧分集集纲生成": (
        "Short-Drama Episode Outlines",
        "Break a short-drama synopsis or overall outline into episode-by-episode outlines: each episode's opening "
        "state, goal and opposition, turning point, payoff, ending tension, and key details carried into the next "
        "episode, with each hook growing naturally out of that episode's outcome. Compares three openings for "
        "episode 1 and plans paywall beats when you specify them. Use it to break a story into episodes or plan "
        "the next batch.",
    ),
    "短剧剧本正文生成": (
        "Write Short-Drama Episodes",
        "Turn short-drama episode outlines into shootable scripts, or revise a script from notes and feedback: "
        "scene headings, action, dialogue, narration, voice-over, sound effects, and on-screen text. Opens with an "
        "immediate hook, shows through action instead of exposition, and estimates runtime from dialogue and beats. "
        "Use it to write an episode script, draft the next episode, or tighten dialogue and pacing.",
    ),
    "场景描写": (
        "Scene Description",
        "Make setting, sensory details, and spatial layout serve the viewpoint character's goal, actions, and "
        "emotional shift instead of decorative scenery.",
    ),
    "代入感强化": (
        "Deepen Immersion",
        "Build emotional engagement through what characters value, their concrete predicament, and active choices "
        "rather than forcing reader sympathy.",
    ),
    "对话生成": (
        "Write Dialogue",
        "Craft action-driven dialogue shaped by character motives, relationships, and information gaps while "
        "keeping each character's voice distinct.",
    ),
    "反转设计": (
        "Design Twists",
        "Shift a character's plan or reframe earlier actions, relationships, and facts using planted evidence "
        "instead of sudden out-of-nowhere identity reveals.",
    ),
    "冲突设计": (
        "Design Conflict",
        "Build conflict from incompatible goals, information gaps, and painful trade-offs that drive character "
        "action rather than simply escalating stronger enemies.",
    ),
}

OFFICIAL_SKILL_ZH_TW: dict[str, tuple[str, str]] = {
    "续写正文": ("續寫正文", "撰寫長篇小說正文：依細綱寫新章節、銜接前文續寫，或擴寫場景與對白，並自我檢查文風與連貫性。"),
    "世界观设定": ("世界觀設定", "設計或補齊世界觀：力量體系、特殊能力、勢力與制度、地理與歷史，並檢查規則漏洞與代價。"),
    "创建大纲": ("建立大綱", "規劃總大綱、分卷大綱與章節細綱，串聯目標、阻礙、抉擇與後果，不寫正文。"),
    "创建角色": ("建立角色", "設計或深化主角、配角、反派與人物關係，保持既有設定與各角色獨特口吻。"),
    "润色修改": ("潤飾修改", "在不改動劇情的前提下修正語病、指稱不明、囉嗦重複與文風漂移。"),
    "节奏控制": ("節奏控制", "診斷並調整章節或段落的速度、密度與張力，找出拖沓、平淡或高潮不足之處。"),
    "钩子设计": ("鉤子設計", "設計章末、章首或段落內的懸念與鉤子，先兌現本章結果，再自然生出下一層壓力。"),
    "开头生成": ("開頭生成", "撰寫、診斷或重寫長篇黃金三章、短篇開頭或短劇第一集，附書名與簡介建議。"),
    "短篇写作": ("短篇寫作", "從靈感一路完成短篇成稿：定下情緒落點、核心框架與分段大綱，分批寫作並檢查。"),
    "去AI味": ("去 AI 味", "從故事邏輯、敘事與語言三層清除套話與 AI 腔，同時保留題材韻味與真實情緒。"),
    "章节审稿": ("章節審稿", "唯讀審稿診斷：檢查角色性格走樣、時間線與物品連貫性、平鋪直敘與真實 AI 腔。"),
    "短剧改编分析": ("短劇改編分析", "評估小說或草稿改編短劇的看點排序、畫面化方案、改編準則與第一集開場。"),
    "短剧故事概要生成": ("短劇故事概要生成", "構思原創或改編短劇的核心衝突、人物張力與整體故事概要。"),
    "短剧分集集纲生成": ("短劇分集集綱生成", "將短劇故事概要拆成逐集集綱，寫清每集的起手狀態、轉折、看點與下集鉤子。"),
    "短剧剧本正文生成": ("短劇劇本正文生成", "將短劇分集集綱寫成可拍攝的劇本正文，或依意見精修台詞與節奏。"),
    "场景描写": ("場景描寫", "讓環境、感官與空間關係服務視角人物的目標、行動和情緒變化。"),
    "代入感强化": ("代入感強化", "用人物珍視的事物、具體處境和主動選擇建立情感參與，而非強迫讀者共鳴。"),
    "对话生成": ("對話生成", "用人物目的、關係和資訊落差生成有行動效果的對白，保持可辨認的聲線。"),
    "反转设计": ("反轉設計", "用已有證據改變人物方案，或重釋已有行為、關係與事實，避免臨時身分翻牌。"),
    "冲突设计": ("衝突設計", "從不相容目標、資訊落差與選擇代價設計衝突，推動人物行動而非單純升級敵人。"),
}

OFFICIAL_SKILL_ID: dict[str, tuple[str, str]] = {
    "续写正文": (
        "Lanjutkan Naskah",
        "Menulis naskah cerita panjang: bab baru dari kerangka detail, lanjutan bab sebelumnya, atau mengembangkan "
        "adegan dan dialog. Memeriksa kondisi karakter, teks sebelumnya, dan catatan gaya genre lebih dulu, lalu "
        "meninjau ulang hasil tulisan agar tetap alami.",
    ),
    "世界观设定": (
        "Bangun Dunia Cerita",
        "Merancang atau melengkapi dunia cerita: sistem kekuatan dan kultivasi, kemampuan khusus, aturan sistem "
        "atau reinkarnasi, faksi, lembaga, geografi, dan sejarah, sekaligus mengecek celah logika dan konsekuensi "
        "aturan agar mendukung pilihan karakter.",
    ),
    "创建大纲": (
        "Buat Kerangka Cerita",
        "Menyusun kerangka utama, kerangka jilid, dan kerangka per bab dengan merangkai tujuan, rintangan, pilihan "
        "tokoh, konsekuensi, serta antagonis bermotif jelas dan plot twist yang terbangun rapi, tanpa menulis isi bab.",
    ),
    "创建角色": (
        "Buat Karakter",
        "Merancang atau memperdalam karakter (tokoh utama, pendukung, antagonis, dan relasi antartokoh) serta "
        "menamai tokoh, faksi, dan lokasi sambil menjaga konsistensi fakta dan ciri khas suara tiap karakter.",
    ),
    "润色修改": (
        "Poles Gaya Bahasa",
        "Memperbaiki bahasa tanpa mengubah alur cerita: tata bahasa, rujukan yang kabur, kalimat bertele-tele, "
        "ritme baca, serta keselarasan gaya penulisan buku. Untuk menghilangkan kesan AI, gunakan Skill Hilangkan Gaya AI.",
    ),
    "节奏控制": (
        "Atur Tempo Cerita",
        "Mendiagnosis dan menyesuaikan kecepatan, kepadatan, dan ketegangan suatu bab atau adegan: menemukan "
        "bagian yang melambat, datar, terlalu ditahan, atau klimaks yang kurang menggigit, lalu memberi saran "
        "pemangkasan atau pengembangan. File hanya diubah jika Anda meminta.",
    ),
    "钩子设计": (
        "Rancang Kail Cerita",
        "Merancang kail di akhir bab, awal bab, atau tengah adegan agar pembaca terus ingin membaca: tuntaskan "
        "hasil bab ini lebih dulu, lalu tumbuhkan tekanan baru secara alami sesuai suasana cerita.",
    ),
    "开头生成": (
        "Tulis Pembukaan",
        "Menulis, mengevaluasi, atau menulis ulang pembukaan: bab pertama atau tiga bab pembuka novel, awal cerita "
        "pendek, atau episode pertama drama pendek, lengkap dengan ide judul dan sinopsis.",
    ),
    "短篇写作": (
        "Tulis Cerita Pendek",
        "Menyusun cerita pendek dari ide hingga naskah tuntas: tentukan emosi dan daya tarik utama, bangun "
        "kerangka dan garis besar bagian, lalu tulis bertahap, simpan ke file proyek, dan periksa hasilnya.",
    ),
    "去AI味": (
        "Hilangkan Gaya AI",
        "Mendeteksi dan menghapus kesan tulisan AI di tiga level (logika cerita, narasi, dan bahasa): kalimat kaku, "
        "penutup klise, rentetan aksi mekanis, dan deskripsi tempelan sambil menjaga emosi asli. Berlaku untuk "
        "novel, cerpen, dan naskah drama pendek.",
    ),
    "章节审稿": (
        "Tinjau Konsistensi Bab",
        "Tinjauan editorial hanya-baca untuk menemukan masalah alih-alih sekadar memuji: mengecek karakter keluar "
        "jalur, konsistensi linimasa, cedera, properti, sudut pandang, plot twist tanpa persiapan, dan gaya AI. "
        "File hanya diubah jika Anda meminta.",
    ),
    "短剧改编分析": (
        "Analisis Adaptasi Drama Pendek",
        "Menilai potensi adaptasi novel atau naskah lama menjadi drama pendek: mengurutkan momen paling memikat "
        "penonton, memilah adegan yang langsung visual atau perlu diubah, menyusun rencana adaptasi, dan "
        "membandingkan opsi pembuka episode 1.",
    ),
    "短剧故事概要生成": (
        "Sinopsis Drama Pendek",
        "Mengembangkan konsep dan sinopsis drama pendek, baik orisinal maupun adaptasi: membandingkan beberapa "
        "premis, mengunci konflik inti, alasan penonton berpihak pada tokoh utama, batas kemampuan khusus, serta "
        "alur ringkas sesuai jumlah episode.",
    ),
    "短剧分集集纲生成": (
        "Kerangka Episode Drama Pendek",
        "Memecah sinopsis drama pendek menjadi kerangka per episode: kondisi awal, tujuan dan hambatan, titik balik, "
        "puncak kepuasan, ketegangan penutup, serta detail penghubung ke episode berikutnya, termasuk opsi pembuka "
        "episode 1 dan titik berbayar.",
    ),
    "短剧剧本正文生成": (
        "Tulis Naskah Drama Pendek",
        "Mengubah kerangka episode drama pendek menjadi naskah siap syuting, atau merevisi naskah dari catatan: "
        "tajuk adegan, aksi, dialog, narasi, sulih suara, efek suara, dan teks layar dengan kail cepat di pembuka "
        "serta estimasi durasi.",
    ),
    "场景描写": (
        "Deskripsi Adegan",
        "Membuat latar, detail pancaindra, dan tata ruang melayani tujuan, tindakan, serta perubahan emosi tokoh "
        "sudut pandang, bukan sekadar hiasan latar.",
    ),
    "代入感强化": (
        "Perkuat Keterlibatan Emosi",
        "Membangun kedekatan emosional lewat hal yang diperjuangkan karakter, dilema konkret, dan pilihan aktif "
        "mereka, bukan memaksa simpati pembaca.",
    ),
    "对话生成": (
        "Tulis Dialog",
        "Menulis dialog yang menggerakkan aksi berdasarkan motif, relasi, dan kesenjangan informasi antartokoh "
        "sambil menjaga karakter suara masing-masing tetap berbeda.",
    ),
    "反转设计": (
        "Rancang Plot Twist",
        "Mengubah arah rencana tokoh atau memaknai ulang tindakan, relasi, dan fakta sebelumnya dengan petunjuk "
        "yang sudah ditanam, bukan pengungkapan identitas mendadak.",
    ),
    "冲突设计": (
        "Rancang Konflik",
        "Membangun konflik dari tujuan yang saling bertabrakan, kesenjangan informasi, dan pilihan berat yang "
        "memicu tindakan tokoh, bukan sekadar menaikkan level musuh.",
    ),
}

OFFICIAL_SKILL_PT: dict[str, tuple[str, str]] = {
    "续写正文": (
        "Continuar o Rascunho",
        "Escreva capítulos longos a partir do roteiro detalhado, dê sequência ao capítulo anterior ou expanda uma "
        "cena ou diálogo. Verifica antes o estado dos personagens, o texto anterior e o estilo da obra, e revisa "
        "o resultado para soar natural.",
    ),
    "世界观设定": (
        "Construir o Universo",
        "Crie ou aprofunde o universo da história: sistemas de poder, habilidades especiais, regras de sistema ou "
        "renascimento, facções, instituições, geografia e história, verificando furos e custos que impulsionem as "
        "escolhas dos personagens.",
    ),
    "创建大纲": (
        "Criar Estrutura da História",
        "Planeje a estrutura geral, os arcos por volume e o roteiro capítulo a capítulo, conectando objetivos, "
        "obstáculos, escolhas, custos e reviravoltas bem preparadas, sem redigir o texto final.",
    ),
    "创建角色": (
        "Criar Personagem",
        "Crie ou aprofunde protagonistas, coadjuvantes, antagonistas e suas relações, além de nomear personagens, "
        "facções e lugares mantendo a coerência com os fatos confirmados e a voz própria de cada um.",
    ),
    "润色修改": (
        "Polir a Prosa",
        "Aprimore a escrita sem alterar o enredo: corrija gramática, referências ambíguas, excessos, ritmo e "
        "consistência com o estilo do livro. Para remover o tom artificial, use Humanizar Texto.",
    ),
    "节奏控制": (
        "Controlar o Ritmo",
        "Diagnostique e ajuste a velocidade, a densidade e a tensão de um capítulo ou trecho: identifique trechos "
        "arrastados, planos ou clímax abaixo do esperado e receba sugestões de corte, expansão ou respiro. Só "
        "altera arquivos quando você pedir.",
    ),
    "钩子设计": (
        "Criar Ganchos",
        "Crie ganchos para finais de capítulo, aberturas ou meio de cena que prendam o leitor: entregue primeiro "
        "o desfecho do capítulo e faça a próxima tensão nascer dele, respeitando o tom da cena.",
    ),
    "开头生成": (
        "Escrever Abertura",
        "Escreva, avalie ou reescreva uma abertura: o primeiro capítulo ou os três capítulos iniciais de um romance, "
        "o início de um conto ou o primeiro episódio de uma série curta, com opções de título e sinopse.",
    ),
    "短篇写作": (
        "Escrever Conto",
        "Leve um conto da ideia ao texto finalizado: defina o impacto emocional, estruture o enredo por seções, "
        "escreva por etapas salvando nos arquivos do projeto e revise o resultado antes de avançar.",
    ),
    "去AI味": (
        "Humanizar Texto",
        "Identifique e elimine o tom artificial de IA em três níveis (lógica narrativa, narração e linguagem): "
        "frases engessadas, encerramentos vazios, listas mecânicas de ações e descrições decorativas, preservando "
        "a emoção autêntica.",
    ),
    "章节审稿": (
        "Revisão de Continuidade",
        "Revisão editorial somente leitura focada em encontrar problemas reais: personagens fora do perfil, falhas "
        "de linha do tempo, ferimentos, objetos, ponto de vista, reviravoltas sem preparo e tom de IA. Só altera "
        "arquivos quando você autorizar.",
    ),
    "短剧改编分析": (
        "Análise de Adaptação para Série Curta",
        "Avalie se um romance ou rascunho funciona como série curta: ordene os momentos de maior impacto para o "
        "público, defina o que vai direto para a tela ou precisa ser adaptado, monte o plano de adaptação e compare "
        "aberturas para o episódio 1.",
    ),
    "短剧故事概要生成": (
        "Sinopse de Série Curta",
        "Desenvolva a premissa e a sinopse de uma série curta original ou adaptada: compare abordagens diferentes, "
        "defina o conflito central, por que o público torce pelo protagonista e o ritmo compatível com o número "
        "de episódios.",
    ),
    "短剧分集集纲生成": (
        "Escalada de Episódios",
        "Divida a sinopse da série curta em roteiros por episódio: ponto de partida, objetivo e oposição, virada, "
        "recompensa, gancho final e detalhes de continuidade, incluindo opções para o episódio 1 e pontos de paywall.",
    ),
    "短剧剧本正文生成": (
        "Escrever Roteiro de Série Curta",
        "Transforme o guia de episódios em roteiro pronto para filmagem, ou revise um roteiro com base em notas: "
        "cabeçalhos de cena, ação, diálogos, narração, efeitos sonoros e letreiros, com gancho imediato e "
        "estimativa de duração.",
    ),
    "场景描写": (
        "Descrição de Cena",
        "Faça o cenário, os detalhes sensoriais e o espaço servirem ao objetivo, às ações e à mudança emocional "
        "do personagem em foco, evitando descrições apenas decorativas.",
    ),
    "代入感强化": (
        "Aprofundar a Imersão",
        "Construa envolvimento emocional por meio do que os personagens valorizam, seus dilemas concretos e "
        "escolhas ativas, em vez de forçar a simpatia do leitor.",
    ),
    "对话生成": (
        "Escrever Diálogos",
        "Crie diálogos movidos por ação, objetivos, relações e assimetrias de informação, preservando a voz "
        "distinta de cada personagem.",
    ),
    "反转设计": (
        "Criar Reviravoltas",
        "Mude os planos de um personagem ou ressignifique ações, relações e fatos anteriores com base em pistas já "
        "plantadas, evitando revelações gratuitas.",
    ),
    "冲突设计": (
        "Criar Conflitos",
        "Construa conflitos a partir de objetivos incompatíveis, lacunas de informação e escolhas difíceis que "
        "movam a ação, em vez de apenas escalar inimigos mais fortes.",
    ),
}

OFFICIAL_SKILL_ES: dict[str, tuple[str, str]] = {
    "续写正文": (
        "Continuar el borrador",
        "Escribe prosa de formato largo: un capítulo nuevo a partir de la escaleta detallada, la continuación del "
        "capítulo anterior o una escena o diálogo ampliado. Revisa primero el estado de los personajes, el texto "
        "previo y el estilo, y verifica que suene natural.",
    ),
    "世界观设定": (
        "Construir el mundo",
        "Diseña o amplía tu mundo: sistemas de poder, habilidades especiales, reglas de sistema o renacimiento, "
        "facciones, instituciones, geografía e historia, revisando incoherencias y costos para que el entorno "
        "impulse las decisiones de los personajes.",
    ),
    "创建大纲": (
        "Crear esquema de la historia",
        "Planifica la estructura general, los arcos por volumen y el esquema capítulo a capítulo, conectando metas, "
        "obstáculos, decisiones, consecuencias y giros bien sembrados, sin redactar todavía la prosa.",
    ),
    "创建角色": (
        "Crear personaje",
        "Diseña o profundiza protagonistas, secundarios, antagonistas y sus vínculos, además de nombrar personajes, "
        "facciones y lugares respetando los hechos confirmados y la voz propia de cada uno.",
    ),
    "润色修改": (
        "Pulir la prosa",
        "Mejora la redacción sin alterar la trama: corrige gramática, referencias confusas, repeticiones, ritmo y "
        "coherencia con el estilo del libro. Para quitar el tono artificial, usa Humanizar texto.",
    ),
    "节奏控制": (
        "Controlar el ritmo",
        "Diagnostica y ajusta la velocidad, densidad y tensión de un capítulo o pasaje: detecta partes lentas, "
        "planas o clímax que se quedan cortos y propone cortes, expansiones o pausas. Los archivos solo cambian "
        "si tú lo pides.",
    ),
    "钩子设计": (
        "Diseñar ganchos",
        "Crea ganchos para finales de capítulo, aperturas o momentos clave que inviten a seguir leyendo: resuelve "
        "primero el cierre del capítulo y haz nacer la siguiente tensión de forma natural según el tono.",
    ),
    "开头生成": (
        "Escribir apertura",
        "Redacta, evalúa o reescribe una apertura: el primer capítulo o los tres primeros capítulos de una novela, "
        "el inicio de un relato corto o el primer episodio de una serie corta, con ideas de título y sinopsis.",
    ),
    "短篇写作": (
        "Escribir relato corto",
        "Lleva un relato corto de la idea al borrador terminado: define el impacto emocional, construye la "
        "estructura por secciones, escribe por tandas guardando en los archivos del proyecto y revisa el resultado "
        "paso a paso.",
    ),
    "去AI味": (
        "Humanizar texto",
        "Detecta y elimina el tono artificial de IA en tres niveles (lógica narrativa, narración y lenguaje): "
        "frases rígidas, cierres vacíos, listas mecánicas de acciones y adornos de relleno, preservando la emoción "
        "genuina.",
    ),
    "章节审稿": (
        "Revisión de continuidad",
        "Revisión editorial de solo lectura enfocada en detectar problemas reales: personajes fuera de carácter, "
        "fallos en la línea de tiempo, heridas, objetos, punto de vista, giros sin sustento y tono de IA. Solo "
        "modifica archivos cuando tú lo pidas.",
    ),
    "短剧改编分析": (
        "Análisis de adaptación a serie corta",
        "Evalúa si una novela o borrador funciona como serie corta: ordena los momentos más atractivos para la "
        "audiencia, distingue qué funciona en pantalla o necesita otro recurso, define el plan de adaptación y "
        "compara aperturas para el episodio 1.",
    ),
    "短剧故事概要生成": (
        "Sinopsis de serie corta",
        "Desarrolla la premisa y la sinopsis de una serie corta original o adaptada: compara distintos enfoques, "
        "fija el conflicto central, por qué el público apoya al protagonista y una sinopsis ajustada al número de "
        "episodios.",
    ),
    "短剧分集集纲生成": (
        "Escaleta por episodios",
        "Divide la sinopsis de una serie corta en esquemas por episodio: punto de partida, objetivo y oposición, "
        "giro, recompensa, tensión final y datos que pasan al siguiente episodio, incluyendo opciones para el "
        "episodio 1 y puntos de pago.",
    ),
    "短剧剧本正文生成": (
        "Escribir guion de serie corta",
        "Convierte la escaleta por episodios en un guion listo para rodar, o revisa un guion con base en "
        "comentarios: encabezados de escena, acción, diálogos, narración, voz en off, efectos de sonido y textos "
        "en pantalla, con gancho inicial y duración estimada.",
    ),
    "场景描写": (
        "Descripción de escenas",
        "Haz que el escenario, los detalles sensoriales y el espacio sirvan al objetivo, las acciones y el cambio "
        "emocional del personaje en foco, evitando paisajes meramente decorativos.",
    ),
    "代入感强化": (
        "Profundizar la inmersión",
        "Genera conexión emocional a partir de lo que valoran los personajes, sus dilemas concretos y sus "
        "decisiones activas, en lugar de forzar la empatía del lector.",
    ),
    "对话生成": (
        "Escribir diálogos",
        "Crea diálogos impulsados por la acción, los motivos, las relaciones y las diferencias de información, "
        "manteniendo la voz única de cada personaje.",
    ),
    "反转设计": (
        "Diseñar giros",
        "Cambia el plan de un personaje o reinterpreta acciones, vínculos y hechos previos usando pistas ya "
        "sembradas, sin revelaciones sacadas de la nada.",
    ),
    "冲突设计": (
        "Diseñar conflictos",
        "Construye conflictos desde metas incompatibles, vacíos de información y decisiones dolorosas que impulsen "
        "la acción, en lugar de limitarse a subir el nivel del enemigo.",
    ),
}

OFFICIAL_SKILL_JA: dict[str, tuple[str, str]] = {
    "续写正文": (
        "続きを執筆",
        "詳細なプロットからの新しい章の執筆、前章の続き、場面や会話の加筆を行います。登場人物の状態や既出の"
        "本文、ジャンルに合った文体を先に確認し、自然な段落構成で仕上げてから文体を自己チェックします。",
    ),
    "世界观设定": (
        "世界観設計",
        "能力・修行体系、特殊スキルや転生ルール、勢力・制度、地理・歴史などの世界観を設計・補完します。"
        "制約や代償を整理して設定の矛盾を防ぎ、人物の選択を動かす土台にします。",
    ),
    "创建大纲": (
        "プロット作成",
        "全体構成、巻別プロット、章ごとの細かなプロットを組み立てます。目的・障害・選択・代償を因果で"
        "つなぎ、根拠のある展開を設計します（本文は書きません）。",
    ),
    "创建角色": (
        "キャラクター設計",
        "主人公・脇役・敵役や人間関係を設計・深掘りし、人名・組織名・地名の考案も行います。既存の設定や"
        "本文を踏まえ、それぞれの口調や個性を保ちます。",
    ),
    "润色修改": (
        "文章の推敲",
        "展開を変えずに文章表現を整えます。文法や指示語の曖昧さ、冗長な説明、読みリズム、作品全体の"
        "文体の揺れを修正します。AIらしい表現を抑えたい場合は「文体を自然に整える」を使います。",
    ),
    "节奏控制": (
        "テンポ調整",
        "章や場面の展開速度・情報密度・緩急を診断して調整します。間延びや平板さ、盛り上がりの不足を"
        "洗い出し、削る・膨らませる・間を置く提案を行います（編集は依頼時のみ実行します）。",
    ),
    "钩子设计": (
        "引きの設計",
        "章末や冒頭、場面の合間に「続きを読む理由」を作る引きを設計します。まずその章の決着をきちんと"
        "描き、そこから次の緊張や疑問を自然に生み出します。",
    ),
    "开头生成": (
        "書き出し作成",
        "長編の冒頭1〜3章、短編の書き出し、ショートドラマ第1話のつかみを執筆・診断・リライトします。"
        "作品の約束と人物の現状から自然に立ち上げ、タイトルやあらすじ案も提案します。",
    ),
    "短篇写作": (
        "短編小説の執筆",
        "着想から完成稿まで短編小説を一貫して仕上げます。読後感と核となる構成、場面割りを作り、"
        "プロジェクトファイルに保存しながら段階的に執筆・確認を進めます。",
    ),
    "去AI味": (
        "文体を自然に整える",
        "物語の運び・語り口・語彙の3層から不自然なAIっぽさを取り除きます。硬すぎる定型表現や大げさな"
        "まとめ、説明的な動作の羅列を抑えつつ、ジャンルらしさと自然な感情を保ちます。",
    ),
    "章节审稿": (
        "章の整合性チェック",
        "ファイルを変更せずに問題点だけを洗い出す編集チェックです。キャラぶれ、時系列・負傷・小道具・"
        "視点の矛盾、伏線のない急展開、不自然な文体を箇所と最小限の修正案付きで報告します。",
    ),
    "短剧改编分析": (
        "ショートドラマ脚色分析",
        "小説や草稿をショートドラマ化する前の分析を行います。見どころの優先順位、そのまま映像化できる"
        "場面と置き換えが必要な場面、改変方針、第1話の冒頭案を比較整理します。",
    ),
    "短剧故事概要生成": (
        "ショートドラマあらすじ作成",
        "オリジナルまたは脚色ショートドラマの物語とあらすじを設計します。複数の切り口を比較したうえで、"
        "核となる対立、主人公への共感ポイント、話数に見合った全体構成をまとめます。",
    ),
    "短剧分集集纲生成": (
        "ショートドラマ話別プロット",
        "ショートドラマのあらすじを各話のプロットへ落とし込みます。開始時の状況、目的と障害、転換点、"
        "カタルシス、次回への引きと引き継ぎ事項を整理し、課金ポイントの構成にも対応します。",
    ),
    "短剧剧本正文生成": (
        "ショートドラマ脚本執筆",
        "話別プロットから撮影可能な脚本を執筆・改稿します。柱、ト書き、セリフ、ナレーション、効果音、"
        "テロップを整え、冒頭のつかみや動作で見せる演出、尺の見積もりまで対応します。",
    ),
    "场景描写": (
        "情景描写",
        "背景や五感の描写、空間配置を単なる飾りにせず、視点人物の目的や行動、感情の揺れに結びつけて描きます。",
    ),
    "代入感强化": (
        "没入感の強化",
        "同情を押し付けるのではなく、人物が大切にしているもの・具体的な窮地・主体的な選択を通して読者の"
        "感情移入を深めます。",
    ),
    "对话生成": (
        "会話文の作成",
        "登場人物の思惑や関係性、情報差から場面を動かす会話文を書き、話者ごとの声色と話し方を明確に書き分けます。",
    ),
    "反转设计": (
        "どんでん返し設計",
        "唐突な後付けではなく、既出の伏線を使って人物の計画を覆したり、過去の行動や関係の意味を鮮やかに塗り替えます。",
    ),
    "冲突设计": (
        "対立・葛藤の設計",
        "単に強い敵を出すのではなく、相容れない目的や情報差、痛みを伴う二者択一から人物を動かす対立を設計します。",
    ),
}

OFFICIAL_SKILL_KO: dict[str, tuple[str, str]] = {
    "续写正文": (
        "본문 이어쓰기",
        "세부 개요에 맞춰 새 화를 쓰거나 이전 화에 이어 쓰고, 장면과 대사를 확장해요. 인물 상태와 앞선 내용, "
        "장르 문체를 먼저 확인한 뒤 자연스럽게 쓰고 문체까지 스스로 점검해요.",
    ),
    "世界观设定": (
        "세계관 설계",
        "능력·수련 체계, 특수 능력, 시스템·회귀 규칙, 세력과 제도, 지리·역사를 설계하거나 보완해요. 제약과 "
        "대가를 점검해 설정 구멍을 막고, 세계관이 인물의 선택을 이끌도록 정리해요.",
    ),
    "创建大纲": (
        "개요 만들기",
        "전체 개요와 권별·화별 개요를 설계해요. 목표, 장애물, 선택과 대가를 인과로 연결하고 설득력 있는 "
        "반전을 짜며, 본문은 쓰지 않아요.",
    ),
    "创建角色": (
        "캐릭터 만들기",
        "주인공, 조연, 악역과 인물 관계를 설계하거나 입체적으로 다듬고, 인물·세력·지명도 지어 줘요. 기존 "
        "설정과 각 캐릭터의 말투를 일관되게 지켜요.",
    ),
    "润色修改": (
        "문장 다듬기",
        "전개는 건드리지 않고 문장만 매끄럽게 고쳐요. 비문과 모호한 지칭, 군더더기, 호흡과 리듬, 작품 "
        "문체와의 일관성을 바로잡아요. AI 문체가 거슬릴 때는 ‘AI 문체 다듬기’를 써 보세요.",
    ),
    "节奏控制": (
        "전개 템포 조절",
        "특정 화나 장면의 속도, 밀도, 긴장감을 진단하고 조절해요. 늘어지거나 밋밋한 구간, 힘이 빠지는 "
        "클라이맥스를 찾아 압축·확장·숨 고르기 방안을 제안해요. 파일은 요청할 때만 수정해요.",
    ),
    "钩子设计": (
        "훅·절단신공 설계",
        "화 말미, 화 도입부, 장면 중간에 다음 화를 누르게 만드는 훅을 설계해요. 이번 화의 결과를 먼저 깔끔하게 "
        "맺은 뒤, 거기서 다음 긴장과 궁금증이 자연스럽게 이어지게 만들어요.",
    ),
    "开头生成": (
        "도입부 쓰기",
        "장편 초반 1~3화, 단편 첫 장면, 숏폼 드라마 1화의 도입부를 쓰거나 진단·개선해요. 작품의 핵심 매력과 "
        "인물의 현재 상황에서 자연스럽게 열고, 제목과 소개글 아이디어도 함께 제안해요.",
    ),
    "短篇写作": (
        "단편 소설 쓰기",
        "아이디어부터 완성고까지 단편 소설을 단계별로 완성해요. 독자가 느낄 여운과 핵심 틀, 구간별 개요를 "
        "세운 뒤 프로젝트 파일에 저장하며 차례로 쓰고 점검해요.",
    ),
    "去AI味": (
        "AI 문체 다듬기",
        "서사 논리·서술 방식·표현 세 층위에서 어색한 AI 문체를 찾아 자연스럽게 고쳐요. 딱딱한 관용구, 공허한 "
        "마무리, 기계적인 동작 나열을 걷어내고 장르의 맛과 진짜 감정을 살려요.",
    ),
    "章节审稿": (
        "원고 화 정합성 검토",
        "파일을 건드리지 않고 문제점만 꼼꼼히 짚어 주는 검토예요. 캐릭터 붕괴, 시간선·부상·소품·시점 오류, "
        "복선 없는 급전개, AI 문체를 위치와 최소 수정안과 함께 알려 줘요.",
    ),
    "短剧改编分析": (
        "숏폼 드라마 각색 분석",
        "소설이나 초고를 숏폼 드라마로 각색하기 전에 핵심 재미를 분석해요. 영상으로 바로 살릴 장면과 바꿔야 "
        "할 장면을 구분하고, 각색 방향과 1화 오프닝 후보를 비교해 줘요.",
    ),
    "短剧故事概要生成": (
        "숏폼 드라마 시놉시스",
        "오리지널 또는 각색 숏폼 드라마의 스토리와 시놉시스를 기획해요. 여러 방향을 비교해 핵심 갈등과 "
        "주인공의 매력, 특수 설정의 제약을 잡고 전체 화수에 맞는 개요를 써요.",
    ),
    "短剧分集集纲生成": (
        "숏폼 드라마 화별 개요",
        "숏폼 드라마 시놉시스를 화별 개요로 쪼개요. 각 화의 시작 상태, 목표와 방해, 전환점, 쾌감 포인트, "
        "엔딩 훅과 다음 화 연결 요소를 정리하고 유료 전환 구간 설계도 지원해요.",
    ),
    "短剧剧本正文生成": (
        "숏폼 드라마 대본 쓰기",
        "화별 개요를 바로 촬영할 수 있는 대본으로 쓰거나 피드백에 맞춰 고쳐요. 씬 헤더, 지문, 대사, 내레이션, "
        "효과음, 자막을 정리하고 첫 비트 훅과 예상 러닝타임까지 챙겨요.",
    ),
    "场景描写": (
        "장면 묘사",
        "배경과 감각 묘사, 공간 배치를 단순한 장식이 아니라 시점 인물의 목표, 행동, 감정 변화에 맞물리게 그려요.",
    ),
    "代入感强化": (
        "몰입감 강화",
        "동정을 강요하지 않고 인물이 소중히 여기는 것, 구체적인 곤경, 능동적인 선택을 통해 독자가 자연스럽게 "
        "빠져들게 해요.",
    ),
    "对话生成": (
        "대사 쓰기",
        "인물의 속내와 관계, 정보 차이를 바탕으로 장면을 밀고 나가는 대사를 쓰고, 인물별 말투를 또렷하게 구분해요.",
    ),
    "反转设计": (
        "반전 설계",
        "갑작스러운 억지 설정 대신 이미 깔아 둔 단서로 인물의 계획을 뒤집거나 앞선 행동과 관계의 의미를 "
        "새롭게 바꿔요.",
    ),
    "冲突设计": (
        "갈등 설계",
        "단순히 더 강한 적을 세우는 대신 서로 부딪히는 목표, 정보 격차, 뼈아픈 선택의 대가로 인물을 움직이는 "
        "갈등을 설계해요.",
    ),
}

OFFICIAL_SKILL_VI: dict[str, tuple[str, str]] = {
    "续写正文": (
        "Viết tiếp bản thảo",
        "Viết chương dài theo dàn ý chi tiết, viết nối tiếp chương trước hoặc mở rộng một cảnh hay đoạn hội thoại. "
        "Kiểm tra trạng thái nhân vật, nội dung trước đó và văn phong thể loại trước khi viết, rồi tự rà soát cho "
        "thật tự nhiên.",
    ),
    "世界观设定": (
        "Xây dựng thế giới quan",
        "Thiết kế hoặc bổ sung bối cảnh thế giới: hệ thống tu luyện và sức mạnh, năng lực đặc biệt, quy tắc hệ "
        "thống hoặc trọng sinh, thế lực, địa lý và lịch sử, đồng thời rà lỗi logic và cái giá phải trả để phục vụ "
        "lựa chọn của nhân vật.",
    ),
    "创建大纲": (
        "Lập dàn ý truyện",
        "Lên dàn ý tổng, dàn ý theo quyển và dàn ý từng chương, xâu chuỗi mục tiêu, trở ngại, lựa chọn, hệ quả "
        "cùng phản diện có động cơ rõ ràng và cú bẻ lái có phục bút, không viết chính văn.",
    ),
    "创建角色": (
        "Xây dựng nhân vật",
        "Thiết kế hoặc đào sâu nhân vật chính, phụ, phản diện cùng mạng lưới quan hệ, đồng thời gợi ý tên người, "
        "thế lực và địa danh sao cho nhất quán với thiết lập và giữ rõ giọng điệu từng người.",
    ),
    "润色修改": (
        "Trau chuốt câu chữ",
        "Chỉnh sửa ngôn từ mà không đụng đến cốt truyện: sửa lỗi diễn đạt, đại từ mơ hồ, câu chữ rườm rà, nhịp "
        "điệu và độ đồng nhất văn phong. Để xử lý giọng văn máy móc, hãy dùng Khử mùi AI.",
    ),
    "节奏控制": (
        "Kiểm soát nhịp truyện",
        "Chẩn đoán và điều chỉnh tốc độ, mật độ và độ căng của một chương hoặc đoạn truyện: chỉ ra chỗ dài dòng, "
        "đều đều hoặc cao trào chưa tới, rồi đề xuất cắt gọn, mở rộng hay tạo khoảng nghỉ. Chỉ sửa tệp khi bạn yêu cầu.",
    ),
    "钩子设计": (
        "Thiết kế móc câu",
        "Tạo móc câu ở cuối chương, đầu chương hoặc giữa cảnh để níu người đọc đọc tiếp: giải quyết trọn vẹn kết "
        "quả chương này trước, rồi để áp lực mới nảy sinh tự nhiên theo đúng không khí truyện.",
    ),
    "开头生成": (
        "Viết mở đầu",
        "Viết, đánh giá hoặc viết lại phần mở đầu: chương đầu hoặc ba chương vàng của truyện dài, mở bài truyện "
        "ngắn hay tập 1 phim ngắn, kèm gợi ý tên truyện và văn án.",
    ),
    "短篇写作": (
        "Viết truyện ngắn",
        "Đưa truyện ngắn từ ý tưởng đến bản thảo hoàn chỉnh: chốt cảm xúc và điểm hút người đọc, dựng khung cốt "
        "truyện và dàn ý từng phần, rồi viết theo từng đợt, lưu vào tệp dự án và kiểm tra kỹ.",
    ),
    "去AI味": (
        "Khử mùi AI",
        "Phát hiện và loại bỏ giọng văn AI ở ba tầng (logic truyện, lối kể và ngôn từ): câu chữ sáo rỗng, đoạn kết "
        "lên gân, chuỗi hành động máy móc và chi tiết thừa, đồng thời giữ trọn chất thể loại và cảm xúc thật.",
    ),
    "章节审稿": (
        "Rà soát tính nhất quán chương",
        "Đọc duyệt chỉ-xem để bắt lỗi thật thay vì khen xã giao: kiểm tra nhân vật lệch tính cách, lỗi mốc thời "
        "gian, thương tích, đạo cụ, góc nhìn, cú bẻ lái thiếu phục bút và mùi AI. Chỉ sửa tệp khi bạn đồng ý.",
    ),
    "短剧改编分析": (
        "Phân tích chuyển thể phim ngắn",
        "Đánh giá truyện hoặc bản thảo trước khi chuyển thể thành phim ngắn: xếp hạng các điểm hút khán giả, phân "
        "loại cảnh lên hình ngay hay cần đổi thủ pháp, lập phương án chuyển thể và so sánh hướng mở màn tập 1.",
    ),
    "短剧故事概要生成": (
        "Tóm tắt cốt truyện phim ngắn",
        "Phát triển ý tưởng và bản tóm tắt phim ngắn gốc hoặc chuyển thể: so sánh vài hướng triển khai, chốt xung "
        "đột cốt lõi, lý do khán giả đứng về phía nhân vật chính và độ dài phù hợp với số tập.",
    ),
    "短剧分集集纲生成": (
        "Dàn ý từng tập phim ngắn",
        "Tách bản tóm tắt phim ngắn thành dàn ý từng tập: trạng thái mở tập, mục tiêu và lực cản, bước ngoặt, điểm "
        "bùng nổ, móc câu cuối tập và chi tiết nối sang tập sau, kèm phương án mở màn tập 1 và tập khóa phí.",
    ),
    "短剧剧本正文生成": (
        "Viết kịch bản phim ngắn",
        "Chuyển dàn ý từng tập thành kịch bản quay được, hoặc chỉnh sửa kịch bản theo góp ý: tiêu đề cảnh, hành "
        "động, lời thoại, lời dẫn, lồng tiếng, hiệu ứng âm thanh và chữ trên màn hình, mở màn có móc câu ngay và "
        "ước lượng thời lượng.",
    ),
    "场景描写": (
        "Miêu tả bối cảnh",
        "Khiến không gian, chi tiết giác quan và bố cục cảnh vật phục vụ trực tiếp cho mục tiêu, hành động và biến "
        "chuyển tâm lý của nhân vật góc nhìn, thay vì tả cảnh trang trí.",
    ),
    "代入感强化": (
        "Tăng độ nhập tâm",
        "Tạo sự đồng cảm tự nhiên qua điều nhân vật trân trọng, tình thế tiến thoái lưỡng nan cụ thể và lựa chọn "
        "chủ động của họ, thay vì ép người đọc thương hại.",
    ),
    "对话生成": (
        "Viết lời thoại",
        "Viết thoại giàu hành động xuất phát từ động cơ, mối quan hệ và độ lệch thông tin giữa các nhân vật, giữ "
        "rõ khẩu khí riêng của từng người.",
    ),
    "反转设计": (
        "Thiết kế cú bẻ lái",
        "Đảo ngược kế hoạch của nhân vật hoặc lật lại ý nghĩa hành động, mối quan hệ và sự kiện trước đó bằng manh "
        "mối đã gieo, tránh lộ thân phận đột ngột vô căn cứ.",
    ),
    "冲突设计": (
        "Thiết kế xung đột",
        "Xây dựng xung đột từ mục tiêu đối nghịch, khoảng trống thông tin và những lựa chọn phải trả giá để thúc "
        "đẩy hành động, thay vì chỉ tăng cấp kẻ địch mạnh hơn.",
    ),
}

OFFICIAL_SKILL_TRANSLATIONS_BY_LANG: dict[str, dict[str, tuple[str, str]]] = {
    "zh-TW": OFFICIAL_SKILL_ZH_TW,
    "en": OFFICIAL_SKILL_EN,
    "id": OFFICIAL_SKILL_ID,
    "pt": OFFICIAL_SKILL_PT,
    "es": OFFICIAL_SKILL_ES,
    "ja": OFFICIAL_SKILL_JA,
    "ko": OFFICIAL_SKILL_KO,
    "vi": OFFICIAL_SKILL_VI,
}
TRANSLATED_SKILL_LANGUAGES: tuple[str, ...] = tuple(OFFICIAL_SKILL_TRANSLATIONS_BY_LANG.keys())


def _resolve_skill_catalog(language: str | None) -> dict[str, tuple[str, str]] | None:
    """Resolve the translated official-skill catalog for ``language``, or ``None`` for Simplified Chinese/empty."""
    if not isinstance(language, str) or not language.strip():
        return None
    first_tag = language.split(",")[0]
    resolved = canonical_language(first_tag)
    if resolved == "zh":
        return None
    if resolved is not None:
        return OFFICIAL_SKILL_TRANSLATIONS_BY_LANG.get(resolved, OFFICIAL_SKILL_EN)
    return None if is_zh_language(first_tag) else OFFICIAL_SKILL_EN


def localized_skill_text(
    *, source: str | None, name: str, description: str | None, language: str | None
) -> tuple[str, str | None]:
    """Return localized ``(name, description)`` for official skills across all 9 locales (English fallback for unsupported non-zh)."""
    if source != "official":
        return name, description
    catalog = _resolve_skill_catalog(language)
    if catalog is None:
        return name, description
    localized = catalog.get(name.strip())
    return localized if localized else (name, description)


def official_names_matching(search: str, language: str = "en") -> list[str]:
    """Stored names of official skills whose localized name/summary (or EN display name alias) contains the search text."""
    needle = search.strip().lower()
    if not needle:
        return []
    catalog = _resolve_skill_catalog(language) or OFFICIAL_SKILL_EN
    matches: list[str] = []
    seen: set[str] = set()
    for stored, (localized_name, localized_description) in catalog.items():
        if needle in localized_name.lower() or needle in localized_description.lower():
            matches.append(stored)
            seen.add(stored)
    # Also allow searching by English official display name in non-English locales without matching noisy EN body substrings.
    if catalog is not OFFICIAL_SKILL_EN:
        for stored, (en_name, _en_description) in OFFICIAL_SKILL_EN.items():
            if stored not in seen and needle in en_name.lower():
                matches.append(stored)
                seen.add(stored)
    return matches
