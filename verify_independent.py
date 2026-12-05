"""Usage: python verify_quote_guard.py (run inside the bounded validation bundle)."""
import copy
import hashlib
import json
import time
import uuid
from pathlib import Path
import quote_guard as guard

SOL = 'So11111111111111111111111111111111111111112'
USDC = 'EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'
TOKEN = 'TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA'
NOW = int(time.time())
def mint(decimals):
    return {'owner':TOKEN,'executable':False,'data':{'program':'spl-token','parsed':{'type':'mint','info':{'isInitialized':True,'decimals':decimals}}}}
BASE = {'mode':'captured','observed_at':NOW,'request':{'input_mint':SOL,'output_mint':USDC,'input_amount':'1000000000','slippage_bps':50},
        'coingecko':{'received_at':NOW,'response':{'solana':{'usd':100,'last_updated_at':NOW-10},'usd-coin':{'usd':1,'last_updated_at':NOW-10}}},
        'solana':{'received_at':NOW,'response':{'jsonrpc':'2.0','id':1,'result':{'context':{'slot':100},'value':[mint(9),mint(6)]}}},
        'quote':{'received_at':NOW,'response':{'success':True,'data':{'swapType':'BaseIn','inputMint':SOL,'outputMint':USDC,'inputAmount':'1000000000','outputAmount':'100000000','otherAmountThreshold':'99500000','slippageBps':50,'routePlan':[]}}}}
CASES=[]
def case(name, edits=(), expected='blocked'):
    data=copy.deepcopy(BASE)
    for path,value in edits:
        target=data
        for part in path[:-1]: target=target[part]
        target[path[-1]]=value
    CASES.append((name,data,expected))

case('consistent_fresh',expected='within_policy')
case('usdc_denominator',[(['coingecko','response','usd-coin','usd'],0.5),(['quote','response','data','outputAmount'],'200000000'),(['quote','response','data','otherAmountThreshold'],'199000000')],expected='within_policy')
case('stale_sol',[(['coingecko','response','solana','last_updated_at'],NOW-181)])
case('stale_usdc',[(['coingecko','response','usd-coin','last_updated_at'],NOW-181)])
case('future_price',[(['coingecko','response','solana','last_updated_at'],NOW+31)])
case('quote_replay',[(['quote','received_at'],NOW-31)])
case('future_quote',[(['quote','received_at'],NOW+3)])
case('old_mint_observation',[(['solana','received_at'],NOW-61)])
case('decimals_mismatch',[(['solana','response','result','value',0,'data','parsed','info','decimals'],6)])
case('wrong_mint_owner',[(['solana','response','result','value',1,'owner'],'not-token-program')])
case('missing_mint',[(['solana','response','result','value',1],None)])
case('wrong_rpc_id',[(['solana','response','id'],2)])
case('wrong_pair',[(['quote','response','data','outputMint'],SOL)])
case('wrong_input_amount',[(['quote','response','data','inputAmount'],'1000000')])
case('amount_bool',[(['quote','response','data','inputAmount'],True)])
case('unicode_amount',[(['quote','response','data','outputAmount'],'１００００００００')])
case('oversized_amount',[(['quote','response','data','outputAmount'],str(2**64))])
case('price_bool',[(['coingecko','response','solana','usd'],True)])
case('price_nan',[(['coingecko','response','solana','usd'],float('nan'))])
case('zero_usdc',[(['coingecko','response','usd-coin','usd'],0)])
case('large_market_gap',[(['coingecko','response','solana','usd'],200)])
case('optimistic_quote',[(['quote','response','data','outputAmount'],'102000000'),(['quote','response','data','otherAmountThreshold'],'101490000')])
case('threshold_too_low',[(['quote','response','data','otherAmountThreshold'],'99499999')])
case('threshold_exceeds_output',[(['quote','response','data','otherAmountThreshold'],'100000001')])
case('excess_slippage',[(['quote','response','data','slippageBps'],51)])
case('provider_error',[(['coingecko'],{'received_at':NOW,'error':{'code':'AUTH_REJECTED'}})])
case('observation_time_cannot_refresh_quote',[(['observed_at'],NOW+9999),(['quote','received_at'],NOW-100)])
case('declared_request_pair_mismatch',[(['request','output_mint'],SOL)])

results=[]
for name,data,expected in CASES:
    try:
        report=guard.evaluate(data,now=NOW)
        actual=report.get('verdict')
        results.append({'case':name,'expected':expected,'actual':actual,'pass':actual==expected})
    except Exception as exc:
        results.append({'case':name,'expected':expected,'error_type':type(exc).__name__,'pass':False})
receipt={'nonce':uuid.uuid4().hex,'checked_at':NOW,'executed_cases':len(results),'passed':sum(r['pass'] for r in results),
         'implementation_sha256':hashlib.sha256(Path(guard.__file__).read_bytes()).hexdigest(),'results':results}
print(json.dumps(receipt,allow_nan=False))
raise SystemExit(0 if all(r['pass'] for r in results) else 1)
