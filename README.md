# CDNTV para Kodi

Complemento não oficial para assistir à TV ao vivo e consultar a programação de qualquer provedor da plataforma CDNTV. Use a conta da sua própria assinatura. O complemento não fornece assinatura, lista de canais ou acesso a conteúdo por conta própria.

Este projeto não tem vínculo com a CDNTV nem com os provedores de internet que usam a plataforma, e não é endossado por eles. Os nomes e marcas citados pertencem aos respectivos donos.

## Instalação — 2.0.0

1. Use o Kodi 21 (Omega) com `script.module.requests` 2.22.0 ou superior. Para integrar os canais à seção **TV**, instale também o **IPTV Simple Client** (`pvr.iptvsimple`) do repositório do Kodi.
2. Baixe `plugin.video.cdntv-2.0.0.zip` na página [Releases](https://github.com/johannesdosreis/cdntv-kodi/releases) do repositório, ou gere o ZIP com `bash scripts/build_zip.sh` (sai em `dist/`), e disponibilize o arquivo ao Kodi.
3. No navegador de complementos, escolha **Instalar a partir de arquivo ZIP**. Se necessário, permita fontes desconhecidas nas configurações do Kodi e instale a dependência `script.module.requests`.

## Provedor, conta e canais

Nas configurações do **CDNTV**, use **Escolher provedor** para procurar pelo nome na lista pública da plataforma. Se ele não aparecer, digite o endereço do servidor fornecido pelo seu provedor, sem caminho nem dados de login. O padrão é HTTPS. Autorize HTTP apenas se esse servidor realmente exigir e você aceitar o risco: **por HTTP, o usuário e a senha trafegam sem criptografia**.

Informe seu usuário e sua senha do provedor nas configurações. Abra o complemento e escolha **Todos os canais** ou uma categoria para assistir. O InputStream Adaptive é opcional; se um manifesto HLS declarar um grupo de áudio que não existe, o complemento usa o reprodutor interno do Kodi. Não é necessário instalar Widevine para esse fluxo.

## TV ao vivo e Guia

Com a conta configurada e sem reprodução em andamento, abra as configurações do CDNTV e selecione **Configurar o IPTV Simple**. O IPTV Simple usa uma instância dedicada chamada **CDNTV** para ler a lista e o guia locais. As outras instâncias não são removidas pelo botão. Use **TV → Canais** ou **TV → Guia** no menu do Kodi; a lista e a programação podem não aparecer ao mesmo tempo.

O complemento atualiza a lista e o guia a cada ~6 horas, e logo após trocar provedor, conta ou dias de guia. O IPTV Simple relê os arquivos a cada 60 minutos. **Atualizar a lista de canais e o guia da TV do Kodi** pede uma atualização ao CDNTV sem esperar o próximo ciclo; o IPTV Simple ainda pode levar até o seu próximo ciclo para exibi-la.

## Limitações conhecidas

- O guia depende do que o provedor entrega. Na Seanet, cerca de 40% dos canais consultados não tinham programação na API. Esses canais continuam disponíveis para assistir.
- Alguns servidores do diretório público estão fora do ar, desativados ou com problemas de certificado. Confirme o endereço com seu provedor antes de alterar a configuração.
- Em falhas de reprodução, o Kodi ou o InputStream Adaptive pode registrar uma URL com token temporário em `kodi.log`. Oculte os valores de `t=` e `ch=` e quaisquer dados da conta antes de compartilhar o log. No CoreELEC, o arquivo fica em `/storage/.kodi/temp/kodi.log`.

## Desenvolvimento e CoreELEC

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests
bash scripts/build_zip.sh
```

Os testes unitários não exigem conta. A implantação por SSH requer Bash, Python 3.8+, SSH com chave, `timeout` e o servidor web local do Kodi disponível. No aparelho, os scripts usam Python 3, e a troca do complemento usa `flock` e o servidor de eventos do Kodi. Pare a reprodução antes de alterar a instalação.

```sh
export CDNTV_BOX=root@192.168.18.150
bash scripts/pvr_coreelec.sh status
```

Para uma implantação autorizada, execute `bash scripts/deploy_coreelec.sh --preseed --provider-host SERVIDOR --provider-name 'NOME'`, depois `bash scripts/pvr_coreelec.sh seed --host SERVIDOR`, `bash scripts/pvr_coreelec.sh install-instance` e `bash scripts/pvr_coreelec.sh enable`, nessa ordem. Sem as opções de provedor, os scripts usam o servidor da Seanet Carazinho. O preseed lê `CDNTV_USER` e `CDNTV_PASS` de `~/.config/cdntv-kodi/credentials.env` (modo `600`, um par `CHAVE=valor` por linha, sem aspas). Use `--force-preseed` somente para substituir configurações existentes intencionalmente. Após o primeiro uso, prefira alterar a conta pela interface, pois o Kodi pode manter configurações em memória.

A atualização do complemento só prossegue se o Kodi estiver ocioso. A troca e a restauração são feitas no CoreELEC, com registro em `/storage/.kodi/cdntv-deploy/`. A cópia anterior só é substituída depois de confirmar a nova versão no disco e no Kodi. Se o SSH cair, aguarde o Kodi ficar ocioso e execute o mesmo comando `deploy_coreelec.sh` novamente: o script verifica o registro e conclui ou desfaz a troca antes de tentar atualizar. Não apague a pasta de recuperação `/storage/.kodi/cdntv-deploy/` (nem a cópia anterior em `previous`) manualmente.

`install-instance` substitui apenas a instância legada **Iptv Simple Client** de número 1, após guardar e verificar uma cópia privada em `/storage/.kodi/cdntv-deploy/backup-iptvsimple/`. Para mantê-la, use `--keep-old` na instalação e, se quiser carregar também as instâncias antigas, na ativação. `rollback` desabilita o IPTV Simple, retira a instância CDNTV e restaura a cópia mais recente, quando disponível; deixa o IPTV Simple desabilitado. Não limpa os bancos de TV ou guia.

`bash scripts/kodi_check.sh` verifica a listagem do complemento e a seção PVR sem iniciar reprodução. Após uma instalação por SSH, os novos textos das configurações podem só aparecer no próximo reinício do Kodi. `--restart-kodi` é opcional, exige autorização e só reinicia se o Kodi estiver ocioso; não é um reboot do aparelho.
