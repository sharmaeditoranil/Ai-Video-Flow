import re,random,math,sys,html
W=sys.argv[1]; LIC="https://license.aivideoflow.in"; WA="https://wa.me/919939800780"; V="1"
def shot(k,cls=""): return f'<svg viewBox="0 0 160 90" preserveAspectRatio="xMidYMid slice" aria-hidden="true"{" class="+chr(34)+cls+chr(34) if cls else ""}><use href="assets/shots.svg#{k}"/></svg>'
def pic(k,extra=""): return f'<div class="pic {extra}">{shot(k)}</div>'
def dl(win="btn",mac="btn ivory"): return f'<div class="btns" data-os><a class="{win}" data-win href="{LIC}/download/windows">Windows par free chalaiye</a><a class="{mac}" data-mac href="{LIC}/download/mac-arm64">Mac par free chalaiye</a></div>'
ONE={"edius-wedding-video-editing":f'<div class="btns"><a class="btn" href="{LIC}/download/windows">Windows par free chalaiye</a></div>',"final-cut-pro-wedding-editing":f'<div class="btns"><a class="btn gold" href="{LIC}/download/mac-arm64">Mac M1 ya naya</a><a class="btn ivory" href="{LIC}/download/mac-x86_64">Intel Mac</a></div>'}
NAV=[("davinci-resolve-wedding-editing","DaVinci"),("premiere-pro-wedding-editing","Premiere"),("edius-wedding-video-editing","EDIUS"),("final-cut-pro-wedding-editing","Final Cut"),("pricing","Price"),("contact","Baat karein")]
def head(title,desc,slug,ld="",img="assets/hero_timeline.jpg"):
    url="https://aivideoflow.in/"+slug
    return f'''<!DOCTYPE html>
<html lang="hi-Latn">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<meta name="author" content="AI Video Flow">
<meta name="theme-color" content="#D6006E">
<link rel="canonical" href="{url}">
<meta property="og:type" content="website">
<meta property="og:url" content="{url}">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{desc}">
<meta property="og:image" content="https://aivideoflow.in/assets/share.jpg">
<meta name="twitter:card" content="summary_large_image">
<link rel="icon" type="image/png" href="assets/icon.png">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Anybody:wdth,wght@50..150,600..900&family=Hind:wght@400;600;700&display=swap" rel="stylesheet">
<link rel="stylesheet" href="css/site.css?v={V}">
{ld}</head>
'''
def top(slug,ink="var(--ivory)",paper="var(--rani)"):
    cur=lambda s:' aria-current="page"' if s==slug else ''
    links="".join(f'<a href="{s}"{cur(s)}>{t}</a>' for s,t in NAV)
    return f'''<a class="skip" href="#main">Seedha content par jaayein</a>
<header class="top" style="--ink:{ink};--paper:{paper}">
<a class="brand" href="./"><img src="assets/icon.png" alt="" width="36" height="36">AI Video Flow</a>
<button class="menu" type="button" aria-expanded="false" aria-controls="nav">Menu</button>
<nav class="nav" id="nav" aria-label="Main">{links}<a class="get" href="./#download">Free download</a></nav>
</header>
'''
CREDITS=f'''<footer class="credits on-wine">
<dl class="roll">
<div><dt>Director</dt><dd>Aap</dd></div>
<div><dt>Assistant editor</dt><dd>AI Video Flow</dd></div>
<div><dt>Founder</dt><dd>Anil Kumar Sharma</dd></div>
<div><dt>Company</dt><dd>Anil Kumar Sharma, AI Video Flow</dd></div>
<div><dt>Location</dt><dd>Siwan, Bihar 841226, India</dd></div>
<div><dt>Phone aur WhatsApp</dt><dd><a href="{WA}">+91 99398 00780</a></dd></div>
<div><dt>Email</dt><dd><a href="mailto:support@aivideoflow.in">support@aivideoflow.in</a></dd></div>
<div><dt>YouTube</dt><dd><a href="https://www.youtube.com/@QuickartPhotographyAcademy/videos">Quickart Photography Academy</a></dd></div>
<div><dt>Payment</dt><dd>Razorpay: UPI, card, net banking</dd></div>
<div><dt>Download</dt><dd><a href="{LIC}/download/windows">Windows</a>, <a href="{LIC}/download/mac-arm64">Mac M1 ya naya</a>, <a href="{LIC}/download/mac-x86_64">Mac Intel</a></dd></div>
</dl>
<nav class="legal" aria-label="Policies"><a href="about">Hamare baare me</a><a href="zero-audio-multicam-sync">Multicam sync</a><a href="pricing">Pricing</a><a href="contact">Contact</a><a href="privacy">Privacy Policy</a><a href="terms">Terms &amp; Conditions</a><a href="refund">Cancellation &amp; Refund</a><a href="shipping">Shipping &amp; Delivery</a></nav>
<p>© 2026 AI Video Flow. DaVinci Resolve, Premiere Pro, EDIUS, Final Cut Pro, Claude, ChatGPT aur Antigravity apni-apni companies ke trademark hain.</p>
</footer>
'''
SHAKE='<svg width="0" height="0" style="position:absolute" aria-hidden="true"><filter id="shake"><feOffset in="SourceGraphic" dx="9" dy="4" result="a"/><feOffset in="SourceGraphic" dx="-8" dy="-3" result="b"/><feComponentTransfer in="a" result="a2"><feFuncA type="linear" slope=".5"/></feComponentTransfer><feMerge><feMergeNode in="b"/><feMergeNode in="a2"/></feMerge><feGaussianBlur stdDeviation="5 .6"/></filter></svg>'
def page(slug,title,desc,body,file=None,ld="",ink="var(--ivory)",paper="var(--rani)",script=""):
    s=head(title,desc,slug,ld)+f"<body>\n{top(slug,ink,paper)}<div id=\"main\">\n{body}\n</div>\n{CREDITS}{script}<script src=\"js/site.js?v={V}\" defer></script>\n</body>\n</html>\n"
    open(f"{W}/{file or slug}.html","w",encoding="utf-8").write(s)
def faq(items,h="Sawaal jo editor poochhte hain"):
    return f'<section class="faq wrap on-ivory" id="faq"><h2>{h}</h2><div>'+"".join(f'<details><summary>{q}</summary><p>{a}</p></details>' for q,a in items)+'</div></section>\n'
def faq_ld(items):
    import json
    strip=lambda t:html.unescape(re.sub("<[^>]+>","",t))
    return json.dumps({"@context":"https://schema.org","@type":"FAQPage","mainEntity":[{"@type":"Question","name":strip(q),"acceptedAnswer":{"@type":"Answer","text":strip(a)}} for q,a in items]},ensure_ascii=False)
def wave(n=240,seed=4,beat=8):
    r=random.Random(seed); o=[]
    for i in range(n):
        e=.35+.35*math.sin(i/n*math.pi)+(.3 if i%beat==0 else 0); h=max(3,44*min(1,e*(.45+.65*r.random()))); o.append(f"M{i*5+2.5} {25-h/2:.1f}v{h:.1f}")
    return f'<svg viewBox="0 0 {n*5} 50" preserveAspectRatio="none" aria-hidden="true"><path d="{"".join(o)}" stroke="#FFB21A" stroke-width="2.4"/></svg>'
BILL=lambda act:f'''<div class="bill on-ivory{' sticky' if act!='link' else ''}">
<div class="bill-h"><span>AI Video Flow</span><small>Siwan, Bihar</small></div>
<div class="pick" role="group" aria-label="Plan ka samay"><button type="button" data-term="month" aria-pressed="false">1 mahina</button><button type="button" data-term="year" aria-pressed="true">1 saal</button></div>
<dl aria-live="polite"><div><dt data-b="name">AI Video Flow, 1 saal</dt><dd data-b="price">₹2,999</dd></div><div><dt data-b="pct">GST 18%</dt><dd data-b="gst">₹539.82</dd></div><div class="sum"><dt>Kul</dt><dd data-b="total">₹3,538.82</dd></div></dl>
<p class="hint" data-b="note"></p>
{'<a class="btn rani" href="buy?term=year">Plan lijiye</a>' if act=='link' else ''}
</div>'''
GETS=["Jitne chahein utne project, roz ki koi seema nahi","Teaser, highlight, full film, reel aur same-day edit","DaVinci Resolve, Premiere Pro, EDIUS aur Final Cut Pro","Apna Claude, ChatGPT ya Antigravity jodne ki suvidha","2 se 8 camera apne aap ek saath milte hain","Naye version apne aap aate hain"]

# ------------------------------------------------------------------ home
reel=[("diya",1.1,"Diya"),("mehndi",1.5,"Mehndi"),("dhol",1.1,"Dhol"),("groom",1.3,"Dulha"),("bride",1.9,"Dulhan"),("aatish",.9,"Aatishbaazi"),("varmala",1.7,"Varmala"),("agni",1.4,"Phere"),("vidaai",1.5,"Vidaai")]
home_faq=[
("Footage internet par upload karni padti hai?","Nahi. App aapke computer par chalta hai aur footage wahin padhta hai. Website se sirf app download hota hai aur plan liya jata hai."),
("EDIUS dongle wala hai. Chalega?","App EDIUS 9, X aur 11 ke liye timeline banata hai, dongle ho ya na ho. Dongle se EDIUS kholkar project khol lijiye, timeline usme bhej di jaati hai."),
("DaVinci ka free version hai. Chalega?","Haan, free aur Studio dono. Blackmagic ki website wala DaVinci sabse achha rehta hai. Mac App Store wale DaVinci me Apple ki pabandiyon ki wajah se kuch kaam haath se karna pad sakta hai."),
("Gaana dena zaroori hai?","Nahi, par dene par cuts beat par baithte hain. Teaser ke liye app gaane ka sabse zordaar hissa khud chunta hai, aur lambi film me gaana khatam nahi hone deta."),
("Do ya teen camera ki shaadi hai.","Sab clips ek hi folder me daal dijiye. App camera ke samay, flash aur aawaaz se unhe ek saath milata hai. Jis camera par shak ho, use list me saaf bata deta hai."),
("Plan khatam ho gaya to purane project?","Woh aapke hain. Timelines aapke editor me aur aapke computer par rehti hain."),
("Naya computer le liya, ya Windows dobara dala.",f'<a href="{WA}">WhatsApp</a> par message kijiye. Hum purane computer se license hata denge, aap naye par wahi key daal dijiye.')]
ld='<script type="application/ld+json">{"@context":"https://schema.org","@type":"SoftwareApplication","name":"AI Video Flow","operatingSystem":"Windows 10, Windows 11, macOS 11 or later","applicationCategory":"MultimediaApplication","description":"Wedding video editing app that turns a folder of footage and a song into teaser, highlight and full film timelines in DaVinci Resolve, Premiere Pro, EDIUS and Final Cut Pro.","offers":{"@type":"AggregateOffer","priceCurrency":"INR","lowPrice":"0","highPrice":"2999","offerCount":"3"}}</script>\n<script type="application/ld+json">'+faq_ld(home_faq)+'</script>\n'
SHEET=[("bride","yes","Chuna. Chehra saaf, muskaan achhi","",0),("brideshut","no","Hataya. Aankhein band","",-3),("groom","yes","Chuna. Hero shot","",0),("dhol","no shaky-li","Hataya. Camera hil raha hai","shaky",2),
("varmala","yes","Chuna. Gaane ke drop par","",0),("bridehide","no","Peechhe rakha. Chehra haath se dhaka","",-2),("bride","no","Peechhe rakha. Yahi angle abhi aaya tha","",3),("kalash","no","Alag rakha. Purani bani hui reel hai","oldreel",-2)]
home=f'''<section class="hero on-rani" id="hero">
<div class="ruler">{"".join(f'<span class="num" style="left:{i*10}%">00:{i*6:02d}</span>' for i in range(10))}<input type="range" min="0" max="1000" value="640" aria-label="Timeline par playhead ghumaiye"></div>
<div class="tracks">
<h1><span class="cut a"><span class="file" aria-hidden="true">Raw footage</span><span class="fit"><span>Folder</span> <span>daaliye.</span></span><i class="grip" aria-hidden="true"></i></span>
<span class="cut b"><span class="file" aria-hidden="true">Wedding teaser</span><span class="fit"><span>Film</span> <span>uthaiye.</span></span><i class="grip" aria-hidden="true"></i></span></h1>
<ul class="reel" aria-hidden="true">{"".join(f'<li style="--l:{l}">{shot(k)}<b>{n}</b></li>' for k,l,n in reel)}</ul>
<div class="wave" aria-hidden="true">{wave()}</div>
</div>
<div class="head" data-t="00:38:10" aria-hidden="true"></div>
<div class="hero-foot wrap"><p class="lead">Shaadi ki footage aur ek gaana dijiye. AI Video Flow achhe shots chunta hai, beat par kaatta hai aur bani-banayi timeline aapke editor me khol deta hai.</p>
<div class="act">{dl("btn gold","btn ivory")}<small>Koi form nahi. Roz <span data-p="free">2</span> project free.</small></div></div>
</section>

<section class="films wrap on-ivory" id="films">
<h2>Ek folder se chaar film.</h2>
<div class="bars">
<div class="bar" style="--w:12.5%;--min:150px;--c:var(--sindoor)"><div class="len"><span>Reel</span></div><p><strong>30 second, khadi</strong>Pehle second me hook, tez cuts, aur dulha-dulhan ka chehra hamesha frame me.</p></div>
<div class="bar" style="--w:25%;--min:200px;--c:var(--gold)"><div class="len"><span>Teaser</span></div><p><strong>60 second</strong>Gaane ka sabse zordaar hissa. Taiyari se shuru, vidaai ke mood par khatam.</p></div>
<div class="bar long wide" style="--w:100%;--c:var(--rani);--k:var(--ivory)"><div class="len"><span>Highlight</span></div><p><strong>4 minute</strong>Poore din ki kahani, rasm ke kram me. Footage kam ho to film chhoti rakhi jaati hai, wahi shot baar-baar nahi dikhaya jaata.</p></div>
<div class="bar long" style="--w:100%;--c:var(--leaf);--k:var(--ivory)"><div class="len"><span>Full film</span></div><p><strong>Jitni footage, utni lambi</strong>Har camera apne track par, samay me mila hua, hilte aur khaali hisse kate hue. Yahan se aage aapka kaam.</p></div>
</div></section>

<section class="jobs on-gold" id="kaam">
<div><h2>Aapke zimme teen kaam.</h2>
<ol><li data-l="3.2" data-t="22.9" data-w="95.2" data-h="7"><b>Folder</b><span>Saari clips ek jagah. Do camera, drone, phone, sab chalega.</span></li>
<li data-l="3.2" data-t="32.9" data-w="47.2" data-h="5.6"><b>Gaana</b><span>MP3 ya WAV. Reference video ho to uska link bhi de sakte hain.</span></li>
<li data-l="3.2" data-t="94.5" data-w="19.2" data-h="6"><b>Button</b><span>Make my edit. Chai banaiye, timeline khulti milegi.</span></li></ol></div>
<div class="screen"><img src="assets/app.webp" width="1500" height="1514" alt="AI Video Flow app: footage folder, gaana aur editor chunne ki screen" loading="lazy"><i aria-hidden="true"></i></div>
</section>

<section class="eye wrap on-wine" id="nazar">
<div class="eye-top"><h2>Pehle kachra bahar.</h2><p class="lead">Har clip dekhi jaati hai: chehra, aankhein, hilna, angle, aawaaz. Jo film me nahi jaana chahiye, woh timeline tak pahunchta hi nahi.</p></div>
<ul class="sheet">{"".join(f'<li class="{c}" style="--r:{r}deg">{pic(k,x)}<span class="say">{t}</span></li>' for k,c,t,x,r in SHEET)}</ul>
</section>

<section class="ed wrap on-gold" id="editors">
<h2>Import? Nahi.</h2>
<p class="lead">Button dabaiye, aapka editor khulta hai aur timeline usme pehle se padi milti hai. Original clips jaisi hain waisi rehti hain.</p>
<div class="ed-list">
<details name="ed" open><summary><img src="assets/edius.png" alt="" loading="lazy">EDIUS<small>9, X aur 11. Dongle ke saath bhi</small></summary><div class="in-ed"><p>25 fps PAL sequence. EDIUS band ho to app intezaar karta hai; aap dongle se project kholte hain aur timeline bhej di jaati hai.</p><a class="btn" href="edius-wedding-video-editing">EDIUS ke baare me</a></div></details>
<details name="ed"><summary><img src="assets/premiere.png" alt="" loading="lazy">Premiere Pro<small>Naya project, sequences ke saath</small></summary><div class="in-ed"><p>App khud naya Premiere project banata hai. Teaser, highlight aur reel alag-alag sequence me, gaana aur sound effects apne track par.</p><a class="btn" href="premiere-pro-wedding-editing">Premiere ke baare me</a></div></details>
<details name="ed"><summary><img src="assets/resolve.png" alt="" loading="lazy">DaVinci Resolve<small>Free aur Studio</small></summary><div class="in-ed"><p>Footage Media Pool me, timelines Edit page par. Log footage ka 10-bit data waise ka waisa, seedha Color page par jaaiye.</p><a class="btn" href="davinci-resolve-wedding-editing">DaVinci ke baare me</a></div></details>
<details name="ed"><summary><img src="assets/fcp.png" alt="" loading="lazy">Final Cut Pro<small>Mac ke liye, naya</small></summary><div class="in-ed"><p>Apni library me saari timelines ek saath khulti hain. Cuts, transitions, slow motion aur music ducking apni jagah par.</p><a class="btn" href="final-cut-pro-wedding-editing">Final Cut ke baare me</a></div></details>
</div></section>

<section class="smart wrap on-ivory" id="smart">
<div class="smart-in"><h2>Boliye, timeline badal jaaye.</h2>
<div class="asks" role="group" aria-label="Namoona: timeline ko badaliye"><button type="button" data-do="bride" aria-pressed="false">Dulhan ki entry se shuru karo</button><button type="button" data-do="varmala" aria-pressed="false">Varmala ko lamba rakho</button><button type="button" data-do="fast" aria-pressed="false">Dhol se shuru, sab cuts tez</button></div></div>
<ul class="line" aria-hidden="true">{"".join(f'<li data-s="{k}" style="--l:{l}">{shot(k)}</li>' for k,l in [("diya",1),("mehndi",1.3),("dhol",1.3),("bride",1.6),("groom",1.4),("varmala",1.6),("agni",1.6),("vidaai",1.5)])}</ul>
<div class="own"><div><h3>Apna AI jodiye</h3><p>Claude, ChatGPT ya Google Antigravity ka jo account aapke paas hai, wahi app me jud jaata hai. Phir AI footage dekhta hai, gaana sunta hai aur aapki Hindi, Hinglish ya English samajhkar edit karta hai. AI ka alag paisa hum nahi lete.</p></div>
<div><h3>Nahi hai? Tab bhi chalega</h3><p>App ka apna AI bina internet ke footage padhta hai aur teaser, highlight, reel aur full film banata hai. Uske liye kuch jodna nahi padta.</p></div></div>
</section>

<section class="vault wrap on-leaf" id="privacy">
<h2>Shaadi client ki. Footage <em>aapke computer ki.</em></h2>
<p class="lead">Footage hamare paas kabhi nahi aati. Apna AI jodne par sirf chhote preview frames aur notes aapke computer se aapke hi account me jaate hain.</p>
</section>

<section class="price wrap on-pink" id="pricing">
<div class="price-in"><div><h2>Ek plan. Sab kuch andar.</h2>
<ul class="gets">{"".join(f"<li>{g}</li>" for g in GETS)}</ul>
<div class="free"><h3>Pehle free chalaiye</h3><p>Roz <span data-p="free">2</span> project, saari films, saare editor. Naam ya number nahi poochha jaata.</p><a class="btn" href="#download">Free download</a></div></div>
{BILL("link")}</div></section>
{faq(home_faq)}
<section class="end wrap on-rani" id="download">
<h2>Aaj raat edit AI karega.</h2>
{dl("btn gold","btn ivory")}
<p class="sub">Windows 10 ya 11, 64-bit. Mac M1 ya naya. <a href="{LIC}/download/mac-x86_64">Intel Mac ka download yahan hai.</a></p>
</section>
<nav class="strip" aria-label="Page ke hisse"><a href="#hero" style="--c:var(--rani);--k:var(--ivory)">Shuruaat</a><a href="#films" style="--c:var(--ivory)">Films</a><a href="#kaam" style="--c:var(--gold)">Kaam</a><a href="#nazar" style="--c:#6A2A48;--k:var(--ivory)">Chhantai</a><a href="#editors" style="--c:var(--gold)">Editors</a><a href="#smart" style="--c:var(--ivory)">Smart AI</a><a href="#privacy" style="--c:var(--leaf);--k:var(--ivory)">Privacy</a><a href="#pricing" style="--c:var(--pink)">Price</a><a href="#faq" style="--c:var(--ivory)">Sawaal</a><a href="#download" style="--c:var(--rani);--k:var(--ivory)">Download</a><i></i></nav>
{SHAKE}'''
page("","AI Video Flow: shaadi ki footage se teaser, highlight aur full film","Shaadi ki footage ka folder aur ek gaana dijiye. AI Video Flow shots chunkar beat par kaatta hai aur timeline DaVinci Resolve, Premiere Pro, EDIUS ya Final Cut Pro me khol deta hai. Free chalaiye.",home,"index",ld)

# ------------------------------------------------------------------ editor pages
def cutword(word,name,cls="a",style=""): return f'<h1 class="cut {cls}" style="{style}"><span class="file" aria-hidden="true">{name}</span><span class="fit"><span>{word}</span></span></h1>'
SIBS=lambda me:'<nav class="sib wrap on-gold" aria-label="Doosre editor"><span>Doosra editor?</span>'+"".join(f'<a href="{s}">{t}</a>' for s,t in NAV[:4]+[("zero-audio-multicam-sync","Multicam sync")] if s!=me)+'</nav>\n'
def product(slug,word,title,desc,lead,steps,facts,fq,bg="on-rani",clip="",ink="var(--ivory)",paper="var(--rani)",fbg="on-wine"):
    b=f'''<section class="phead {bg}">{cutword(word,"Wedding timeline","a",clip)}<p class="lead">{lead}</p>{dl("btn gold" if bg!="on-gold" else "btn","btn ivory") if slug not in ONE else ONE[slug]}</section>
<section class="how wrap on-ivory"><h2>{steps[0]}</h2><ol>{"".join(f"<li>{pic(k)}<h3>{h}</h3><p>{t}</p></li>" for k,h,t in steps[1])}</ol></section>
<section class="facts wrap {fbg}">{"".join(f"<div><h3>{h}</h3><p>{t}</p></div>" for h,t in facts)}</section>
{faq(fq)}{SIBS(slug)}'''
    page(slug,title,desc,b,ld='<script type="application/ld+json">'+faq_ld(fq)+'</script>\n',ink=ink,paper=paper)
product("davinci-resolve-wedding-editing","DaVinci","DaVinci Resolve wedding editing: timeline apne aap | AI Video Flow","Shaadi ki footage se DaVinci Resolve Free ya Studio me teaser, highlight aur multicam full film timeline. 10-bit Log footage jaisi hai waisi rehti hai.",
"DaVinci Resolve me shaadi ka rough cut banane ki jagah seedha grading se shuru kijiye. Free ho ya Studio, timeline Edit page par taiyar milti hai.",
("Footage se Color page tak",[("drone","Folder aur gaana","Camera, drone aur phone ki clips ek folder me. Gaana saath me."),("bride","App chhantai karta hai","Hilte, dhundhle aur aankhein-band shots hatte hain. Cuts beat par baithte hain."),("aatish","DaVinci khulta hai","Footage Media Pool me aur har film ki alag timeline. Aap grade shuru kijiye.")]),
[("Log aur RAW jaise the, waise","Timeline aapki original files ko hi jodti hai. S-Log3, C-Log ya Blackmagic RAW ka data badalta nahi, kyunki kuch bhi dobara encode nahi hota. Sirf slow ya fast motion wale cuts alag file me banaye ja sakte hain."),
("Free me bhi","DaVinci 21.1 se free version me bahar ke app ka seedha control band hai. Isliye app timeline ko DaVinci ke apne Scripts menu ke raaste kholta hai. Mac par ek baar Accessibility ki permission deni hoti hai."),
("Do se aath camera","Full film me har camera apne track par aata hai, samay me mila hua. Saath me ek alag timeline milti hai jisme angles badle hue hain.")],
[("Kaunsa DaVinci install karun?","Blackmagic Design ki website wala. Mac App Store ka DaVinci Apple ke sandbox me chalta hai, isliye usme timeline haath se import karni pad sakti hai."),("Kya footage compress hoti hai?","Nahi. App clips ko sirf padhta hai. Timeline me aapki original file hi lagti hai."),("Transitions aur music bhi aate hain?","Haan. Gaana, sound effects, dissolve aur bolne wali jagah par music ka dheema hona timeline me hi aata hai.")])
product("premiere-pro-wedding-editing","Premiere","Premiere Pro wedding editing: ready sequences | AI Video Flow","Adobe Premiere Pro me shaadi ka teaser, highlight, 9:16 reel aur multicam full film ready sequence ke roop me. Naya project apne aap banta hai.",
"App Premiere Pro me naya project banakar usme har film ki sequence rakh deta hai. Aap Lumetri, titles aur apne presets se aage badhiye.",
("Folder se sequence tak",[("mehndi","Folder aur gaana","Mehndi se vidaai tak ki saari clips, ek hi folder me."),("dhol","Beat par cuts","App gaane ki beat, drop aur chorus dhoondhkar shots unpar bithata hai."),("ring","Premiere khulta hai","Teaser, highlight, reel aur full film: har ek apni sequence me.")]),
[("Reel me chehra kat-ta nahi","9:16 reel me har shot ka frame main chehre ke hisaab se khisakta hai, taaki dulha-dulhan beech me rahein."),
("Sab kuch normal clips","Koi band ya nested jugaad nahi. Clips, audio, transitions aur markers waise hi hain jaise aap khud lagate. Adjustment layer, MOGRT, LUT, sab chalta hai."),
("Kyun chuna, woh bhi likha","Timeline ke marker batate hain ki shot kyun rakha gaya: drop par, wide ke baad close-up, ya rasm ke kram ki wajah se.")],
[("Premiere ka kaunsa version chahiye?","Naye versions par yeh sabse achha chalta hai. Free me chalakar apne version par dekh lijiye, phir plan lijiye."),("Kya mere purane project ko chhedta hai?","Nahi. App apna alag project banata hai."),("Purana edit dobara bhejna ho?","App me Open again in editor dabaiye, wahi timelines phir khul jaati hain.")],bg="on-wine",clip="background:var(--pink)",paper="var(--wine)",fbg="on-leaf")
product("edius-wedding-video-editing","EDIUS","EDIUS wedding video editing: 25 fps timeline | AI Video Flow","EDIUS 9, X aur 11 ke liye 25 fps shaadi ki timeline. Dongle ke saath bhi. Teaser, highlight, reel aur multicam full film.",
"Lagan me rough cut par raat mat jagiye. App 25 fps PAL sequence banata hai aur aapke khule hue EDIUS project me bhej deta hai.",
("Dongle lagaiye, project kholiye",[("kalash","Folder aur gaana","Shaadi ki saari footage ka folder chuniye. Gaana bhi."),("groom","EDIUS kholiye","Seedha ya dongle ke launcher se. App 15 minute tak project khulne ka intezaar karta hai."),("vidaai","Timeline aa jaati hai","Teaser, highlight aur full film. Aap title, mixing aur apne plugin lagaiye.")]),
[("25 fps, PAL","Indian shaadi ka standard. 50 fps ya 23.976 ki clips bhi ho to timeline 25 par sahi samay ke saath banti hai."),
("Bina mic wale camera","Drone aur candid camera me aawaaz nahi hoti. App stage ke flash, roshni aur camera ke samay se unhe milane ki koshish karta hai, aur shak ho to bata deta hai."),
("Aapke mixing project","Pehle se bane title aur mixing project wahi rehte hain. Nayi timeline ko unme copy kar lijiye.")],
[("Kaun se version?","EDIUS 9, X aur 11. App unke liye XML aur EDL dono banata hai, taaki purane version me bhi raasta rahe."),("EDIUS administrator mode me khula hai to?","Windows ek administrator app ko doosre se alag rakhta hai. Aisa ho to app bata deta hai; AI Video Flow ko bhi administrator se kholiye."),("Mac par EDIUS?","EDIUS sirf Windows par chalta hai. Mac ki app me bhi EDIUS chun sakte hain: timeline ki files ban jaati hain, unhe footage wali drive ke saath EDIUS wale PC par le jaakar import kar lijiye.")],bg="on-gold",clip="background:var(--rani);color:var(--ivory)",ink="var(--wine)",paper="var(--gold)",fbg="on-wine")
product("final-cut-pro-wedding-editing","Final Cut","Final Cut Pro wedding editing: ready library | AI Video Flow","Mac par Final Cut Pro me shaadi ka teaser, highlight, reel aur multicam full film. Library aur projects apne aap khulte hain, import nahi karna padta.",
"Mac par Final Cut Pro chalate hain? App ek nayi library me har film ka project kholkar deta hai. Na XML dhoondhna, na import karna.",
("Folder se library tak",[("diya","Folder aur gaana","Mac ya bahar ki drive par rakhi footage. Copy nahi hoti, wahin se judti hai."),("varmala","App edit karta hai","Rasm ka kram, alag-alag angles, aur cuts gaane ki beat par."),("aatish","Final Cut khulta hai","Teaser, highlight, reel aur full film apni library me taiyar.")]),
[("Aapki library alag","App har shaadi ki apni library banata hai. Aapki purani libraries ko haath nahi lagta."),
("Connected clips, roles, ducking","Gaana aur sound effects alag lane me aate hain. Jahan koi bol raha ho, wahan music apne aap neeche jaata hai."),
("Reel ke liye 9:16 project","Khade video ka project alag banta hai, chehre ke hisaab se frame kiya hua.")],
[("Footage copy hoti hai?","Nahi. Library original files ko jodti hai, isliye disk par jagah do baar nahi lagti."),("Intel Mac par chalega?",f'App ka Intel Mac version alag hai, <a href="{LIC}/download/mac-x86_64">yahan se lijiye</a>.'),("iPad wala Final Cut?","Abhi sirf Mac.")],bg="on-leaf",paper="var(--leaf)",fbg="on-rani")
product("zero-audio-multicam-sync","Multicam","Bina audio multicam sync, shaadi ke liye | AI Video Flow","2 se 8 camera aur drone ki shaadi footage ko flash, roshni, samay aur aawaaz se milaiye. Clapboard nahi chahiye. DaVinci, Premiere, EDIUS aur Final Cut me.",
"Drone me aawaaz nahi, candid camera ki ghadi galat, aur clapboard kisi ne lagaya nahi. App in sab ko ek timeline par milata hai.",
("Teen ishaare, ek timeline",[("aatish","Flash aur roshni","Photographer ka flash har camera me ek hi pal chamakta hai. Wahi pal milaya jaata hai."),("dhol","Aawaaz","Jin camera me mic chala, unka dhol, gaana aur bheed ek doosre se milaye jaate hain."),("drone","Camera ka samay","Timecode aur recording ka samay. Ghadi aage-peechhe ho to farak nikala jaata hai.")]),
[("Shak ho to chhupata nahi","Jis camera ka milaan pakka na ho, app uska naam lekar likh deta hai: is camera ki jagah dekh lijiye. Uski clips kram me ek saath rakhi milti hain."),
("Do timeline milti hain","Ek me har camera apne track par, poori footage ke saath. Doosri me angles badle hue, seedha dekhne layak."),
("Copy ki hui clips bhi","Clips copy karne se unki tareekh badal jaati hai. App yeh pakad leta hai aur file number se sahi kram lagata hai.")],
[("Kitne camera tak?","2 se 8 camera ke liye banaya gaya hai."),("Clapboard ya taali zaroori hai?","Nahi. Par ek baar taali baja dein to aawaaz ka milaan aur pakka ho jaata hai."),("Kis editor me milega?","DaVinci Resolve, Premiere Pro, EDIUS aur Mac par Final Cut Pro.")],bg="on-rani",clip="background:var(--gold)")

# ------------------------------------------------------------------ pricing, buy, about, contact
pf=[("GST alag se lagta hai?","Haan, jahan lagu ho. Bill par plan ka daam, GST aur kul rakam teeno alag dikhte hain, payment se pehle."),("Apna GST number de sakta hun?","Haan. Buy page par apna GSTIN aur business ka naam likhiye. Yeh aapki marzi par hai, khaali bhi chhod sakte hain."),("Plan apne aap renew hota hai?","Nahi. Jitne samay ka plan liya, utne samay chalta hai. Aage chahiye ho to dobara lijiye."),("Pehle wedding pack liya tha.","Aapka pack pehle jaisa chalta rahega. Naye pack ab nahi bikte, kyunki ek plan me sab kuch aa gaya."),("Key kab milti hai?","Payment poora hote hi screen par, aur email par bhi."),("Paisa wapas?",'Pehle 7 din ke niyam <a href="refund">Refund Policy</a> me saaf likhe hain.')]
page("pricing","Price: ₹399 mahina ya ₹2,999 saal, plus GST | AI Video Flow","AI Video Flow ka ek hi plan hai: ₹399 mahina ya ₹2,999 saal, plus GST. Saari films, saare editor, unlimited project. Pehle free chalaiye.",
f'''<section class="phead on-pink"><h1>Ek plan. Koi credit nahi.</h1><p class="lead"><b data-p="m">₹399</b> mahina ya <b data-p="y">₹2,999</b> saal<span data-p="gst"> + GST</span>. Saal ka plan <span data-p="ym">₹250</span> mahina padta hai, monthly se <span data-p="save">37%</span> kam.</p></section>
<section class="price wrap on-pink" style="padding-top:10px"><div class="price-in"><div><ul class="gets" style="margin-top:0">{"".join(f"<li>{g}</li>" for g in GETS+["1 computer. Computer badle to license bhi badal jaata hai"])}</ul>
<div class="free"><h3>Free</h3><p>Roz <span data-p="free">2</span> project. Wahi films, wahi editor, wahi Smart AI. Naam ya number nahi poochha jaata.</p><a class="btn" href="./#download">Free download</a></div></div>{BILL("link")}</div></section>
{faq(pf,"Paise ke sawaal")}''',ink="var(--wine)",paper="var(--pink)",ld='<script type="application/ld+json">'+faq_ld(pf)+'</script>\n')
page("buy","Plan lijiye | AI Video Flow","AI Video Flow ka plan UPI, card ya net banking se lijiye. Daam, GST aur kul rakam payment se pehle dikhti hai. License key turant screen par aati hai.",
f'''<section class="phead on-rani" style="padding-bottom:34px"><h1>Bill dekhiye, phir pay.</h1></section>
<section class="formwrap wrap on-ivory"><div>
<form class="f" id="buy" novalidate-off>
<label class="full">Poora naam<input name="name" required maxlength="80" autocomplete="name"></label>
<label>Email<input name="email" type="email" required maxlength="120" autocomplete="email"></label>
<label>Phone<input name="phone" type="tel" required minlength="10" maxlength="16" autocomplete="tel"></label>
<label class="chk full"><input type="checkbox" id="want-gst"><span>Bill par mera GST number chahiye</span></label>
<div class="full" id="gst-fields" hidden><div style="display:grid;gap:18px"><label>GSTIN<input name="gstin" maxlength="15" autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="15 akshar"></label><label>Business ka naam<input name="business" maxlength="120" autocomplete="organization"></label></div></div>
<p class="err" role="alert"></p>
<button class="btn rani full" id="pay" type="submit">Pay karein</button>
<p class="full">Key isi screen par aur aapke email par aati hai. Payment Razorpay se hota hai: UPI, card ya net banking. <a href="refund">Refund ke niyam</a>, <a href="terms">Terms</a>.</p>
</form><div id="done" class="card" tabindex="-1" hidden style="margin-top:0"></div></div>
{BILL("form")}</section>''',script='<script src="https://checkout.razorpay.com/v1/checkout.js" defer></script>\n')
page("about","Hamare baare me: Anil Kumar Sharma | AI Video Flow","AI Video Flow Siwan, Bihar me bana. Founder Anil Kumar Sharma, wedding filmmaker aur AI Photo Flow tatha AI Bot Flow ke founder.",
f'''<section class="phead on-leaf"><h1>Siwan me bana. Shaadi ke mausam me pakka.</h1></section>
<section class="person wrap on-ivory"><img src="assets/anil-sharma-mentor.webp" width="480" height="480" alt="Anil Kumar Sharma"><div><h2>Anil Kumar Sharma</h2><p>Das saal se zyada shaadi aur commercial video par kaam karne ke baad ek baat saaf thi: film banane me mazaa hai, 100 GB footage chhaantne me nahi. Usi ke liye AI Video Flow bana.</p><p>Anil iske founder hain. AI Photo Flow aur AI Bot Flow bhi unhone banaye hain, aur woh Quickart Photography Academy ke YouTube channel par editing sikhaate hain.</p><p><a class="btn" href="contact">Anil ki team se baat kijiye</a></p></div></section>
<section class="facts wrap on-gold"><div><h3>AI rough cut kare, film aap banaiye</h3><p>Colour, sound aur kaun sa lamha kitni der tak rukega, yeh aapka hunar hai. App sirf woh ghante bachata hai jo sync, chhantai aur beat dhoondhne me jaate hain.</p></div><div><h3>Computer aapka, footage aapki</h3><p>Isliye shuru se desktop app banaya. Client ki shaadi kisi server par chadhane ki zaroorat nahi padti.</p></div><div><h3>Aapka editor nahi badalna</h3><p>EDIUS, Premiere, DaVinci ya Final Cut. Jis par haath baitha hai, timeline usi me aati hai.</p></div></section>''',paper="var(--leaf)")
page("contact","Contact aur support | AI Video Flow","AI Video Flow support: WhatsApp aur phone +91 99398 00780, email support@aivideoflow.in. Somvaar se Shanivaar, subah 10 se raat 8.",
f'''<section class="phead on-gold"><h1>Atak gaye? Likhiye.</h1><p class="lead">Somvaar se Shanivaar, subah 10 se raat 8 baje tak.</p></section>
<section class="formwrap wrap on-ivory"><form class="f" id="ask">
<label>Aapka naam<input name="name" required maxlength="80" autocomplete="name"></label><label>Studio (zaroori nahi)<input name="studio" maxlength="120" autocomplete="organization"></label>
<label>Editing software<select name="software"><option>EDIUS</option><option>Premiere Pro</option><option>DaVinci Resolve Free</option><option>DaVinci Resolve Studio</option><option>Final Cut Pro</option></select></label>
<label>Kis baare me<select name="topic"><option>License key</option><option>Naye computer par license</option><option>App me dikkat</option><option>Editor me timeline nahi khuli</option><option>Plan aur payment</option><option>Kuch aur</option></select></label>
<label class="full">Aapki baat<textarea name="message" required maxlength="1500"></textarea></label>
<button class="btn rani full" type="submit">WhatsApp par bhejiye</button><p class="full">Button dabane par WhatsApp khulega, message pehle se likha hoga. Website aapka message save nahi karti.</p></form>
<div class="ways"><a href="{WA}"><b>WhatsApp</b>+91 99398 00780</a><a href="tel:+919939800780"><b>Phone</b>+91 99398 00780</a><a href="mailto:support@aivideoflow.in"><b>Email</b>support@aivideoflow.in</a><div><b>Pata</b>AI Video Flow Office, Siwan, Bihar 841226, India<br>Proprietor: Anil Kumar Sharma</div></div></section>
{faq([("Payment ho gaya, key nahi mili.",f'Razorpay ka Payment ID ya apna phone number <a href="{WA}">WhatsApp</a> par bhejiye. Hum dekhkar key bhej denge.'),("Naye computer par license kaise jaayega?","WhatsApp par apni key aur email bhejiye. Hum purana computer hata denge, phir aap naye par key daal dijiye."),("Kya aap mera computer dekhkar madad karte hain?","Zaroorat ho to AnyDesk par, aapki permission se.")],"Jaldi wale jawaab")}''',ink="var(--wine)",paper="var(--gold)")
exec(open(__file__.replace("build.py","legal.py")).read())
