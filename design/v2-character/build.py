import os
os.chdir(os.path.dirname(os.path.abspath(__file__)))
src=open('src.html').read()
head=src[:src.index('<style>')+len('<style>')]
head=head.replace('<meta name="referrer" content="no-referrer">','<meta name="referrer" content="no-referrer">\n<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; img-src data:; font-src data:; style-src \'unsafe-inline\'; script-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">')
head=head.replace('Minecraft server: theme mockups','Server start page: title-screen mockup')
MOCKFIX='.mock { left: auto; right: 8px; bottom: auto; top: 8px; z-index: 40; } .mock summary { float: right; } .mock .panel { clear: both; }\n'
mockcss=src[src.index('/* ---------- mockup-only controls'):src.index('</style>')]
base=open('styles.css').read().replace('__FONT__',open('../fontdl/ps2p.b64').read())
html=(head+base+mockcss+MOCKFIX+'</style>\n</head>\n<body>\n'+open('body.html').read()+
      '\n<script>\n'+open('ui.js').read()+'\n'+open('canvas.js').read()+'\ninit();\n</script>\n</body>\n</html>\n')
import base64, glob
tex = {os.path.basename(f)[:-4]: 'data:image/png;base64,' + base64.b64encode(open(f,'rb').read()).decode() for f in sorted(glob.glob('textures/*.png'))}
import json
html = html.replace('<script>\n', '<script>\n// Pixel Perfection textures by XSSheep (CC BY-SA 4.0), inlined unmodified from textures/\nconst TEXTURE_FILES = ' + json.dumps(tex) + ';\n', 1)
open('mc-start-page-mockups.html','w').write(html)
