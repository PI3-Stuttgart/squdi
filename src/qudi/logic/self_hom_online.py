"""Streaming self-HOM broad candidate pairs; NumPy engine + TimeTagger adapter.

No E/M/L fit, fluorescence cut, aligned-time cut or CRC rejection is applied
at acquisition. The engine vectorizes marker handling; it does not loop over
millions of empty attempts in Python and requires no additional JIT package.
"""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
import numpy as np

TAG_DTYPE=np.dtype([('time','<i8'),('channel','<i4'),('type','<i4')])


class PairAccumulator:
    def __init__(self,detector_channels,reference_channel,begin_channel,end_channel,
                 expected_shots,max_attempt_offset=20,arrival_range_ns=(0.,800.),
                 histogram_bin_ns=.2,max_clicks_per_attempt=256,max_pairs=2_000_000):
        channels=[*detector_channels,reference_channel,begin_channel,end_channel]
        if len(channels)!=5 or len(set(channels))!=5:raise ValueError('Five distinct input channels required')
        if int(max_attempt_offset)!=max_attempt_offset or max_attempt_offset<0:raise ValueError('Invalid attempt offset')
        if int(expected_shots)!=expected_shots or expected_shots<1:raise ValueError('Positive expected_shots required')
        if max_clicks_per_attempt<1 or max_pairs<1:raise ValueError('Positive buffer limits required')
        window=np.rint(np.asarray(arrival_range_ns)*1000).astype(np.int64)
        bin_ps=int(round(histogram_bin_ns*1000))
        if len(window)!=2 or window[0]>=window[1] or bin_ps<1:raise ValueError('Invalid arrival range/bin')
        self.channels=np.asarray(channels,dtype=np.int32);self.window=window;self.bin_ps=bin_ps
        self.limit=int(expected_shots);self.max_offset=int(max_attempt_offset);self.max_pairs=int(max_pairs)
        self.max_clicks=int(max_clicks_per_attempt)
        self.state=np.zeros(5,dtype=np.int64) # completed attempts at index 3; errors at 4
        self.hist=np.zeros((2,int(np.ceil((window[1]-window[0])/bin_ps))),dtype=np.int64)
        self.parts=[];self.pair_count=0;self.error=None
        self.pending=np.empty(0,dtype=TAG_DTYPE)
        self.history=[np.empty((0,2),dtype=np.int64),np.empty((0,2),dtype=np.int64)]
        self.last_time=None
        self.error_details=None

    def fail(self,message):
        self.error=message;self.state[4]+=1

    def feed(self,tags):
        if self.error:return
        if self.state[3]>=self.limit:return
        bad=tags['type']!=0
        if np.any(bad):
            events=tags[bad];types,counts=np.unique(events['type'],return_counts=True)
            names={1:'Error',2:'OverflowBegin',3:'OverflowEnd',4:'MissedEvents'}
            first=events[0]
            self.error_details=dict(completed_attempts=int(self.state[3]),
                event_types={names.get(int(t),str(t)):int(c) for t,c in zip(types,counts)},
                first_time_ps=int(first['time']),first_channel=int(first['channel']),
                missed_events=int(np.sum(events['missed_events'])) if 'missed_events' in tags.dtype.names else None)
            self.fail('TimeTagger error/overflow/missed events: '+json.dumps(self.error_details,sort_keys=True))
            return
        # Copy only registered channels; callbacks can contain other measurements' tags.
        select=np.isin(tags['channel'],self.channels)
        fresh=np.empty(np.count_nonzero(select),dtype=TAG_DTYPE)
        for key in TAG_DTYPE.names:fresh[key]=tags[key][select]
        if len(fresh):
            if np.any(np.diff(fresh['time'])<0) or (self.last_time is not None and fresh['time'][0]<self.last_time):
                self.fail('Nonmonotonic incoming timestamps');return
            self.last_time=int(fresh['time'][-1])
        data=np.concatenate((self.pending,fresh));ch=data['channel'];times=data['time']
        starts=np.flatnonzero(ch==self.channels[3]);ends=np.flatnonzero(ch==self.channels[4])
        if not len(starts):return # Initial partial gate before recorder start is ignored.
        ends=ends[ends>starts[0]]
        n=min(len(starts),len(ends),self.limit-int(self.state[3]))
        if not n:
            self.pending=data[starts[0]:].copy()
            if len(self.pending)>1_000_000:self.fail('Unclosed attempt exceeded pending-tag safety limit')
            return
        starts=starts[:n];ends=ends[:n]
        if np.any(ends<starts) or np.any(ends[:-1]>starts[1:]):
            self.fail('Malformed/missing begin or end markers');return
        # A second begin before the final selected end is also malformed.
        if np.count_nonzero(ch[:ends[-1]+1]==self.channels[3])!=n:
            self.fail('Nested begin marker');return
        ref_indices=np.flatnonzero(ch==self.channels[2])
        left=np.searchsorted(ref_indices,starts,side='right');right=np.searchsorted(ref_indices,ends)
        if np.any(right-left!=1):self.fail('Each completed gate must contain exactly one reference');return
        references=times[ref_indices[left]]
        old=int(self.state[3]);streams=[]
        for d in range(2):
            click=np.flatnonzero((ch==self.channels[d])&(np.arange(len(ch))<=ends[-1]))
            idx=np.searchsorted(starts,click,side='right')-1
            valid=(idx>=0);click=click[valid];idx=idx[valid]
            valid=click<ends[idx];click=click[valid];idx=idx[valid]
            delay=times[click]-references[idx]
            valid=(delay>=self.window[0])&(delay<self.window[1]);idx=idx[valid];delay=delay[valid]
            if len(idx) and np.max(np.bincount(idx,minlength=n))>self.max_clicks:
                self.fail('Photon buffer overflow: max_clicks_per_attempt exceeded');return
            self.hist[d]+=np.bincount((delay-self.window[0])//self.bin_ps,minlength=self.hist.shape[1])
            streams.append(np.concatenate((self.history[d],np.column_stack((idx+old,delay)))))
        a,b=streams
        left=np.searchsorted(b[:,0],a[:,0]-self.max_offset)
        right=np.searchsorted(b[:,0],a[:,0]+self.max_offset,side='right')
        lengths=right-left;total=int(lengths.sum())
        if total>self.max_pairs:
            self.fail('Candidate pair buffer exceeded max_pairs');return
        ia=np.repeat(np.arange(len(a)),lengths)
        ib=np.repeat(left,lengths)+np.arange(total)-np.repeat(np.cumsum(lengths)-lengths,lengths)
        new=(a[ia,0]>=old)|(b[ib,0]>=old);ia=ia[new];ib=ib[new]
        records=np.column_stack((a[ia,0],b[ib,0],a[ia,1],b[ib,1]))
        if self.pair_count+len(records)>self.max_pairs:
            self.fail('Candidate pair buffer exceeded max_pairs');return
        if len(records):self.parts.append(records);self.pair_count+=len(records)
        self.state[3]+=n
        for d,stream in enumerate(streams):
            self.history[d]=stream[stream[:,0]>=int(self.state[3])-self.max_offset].copy()
        self.pending=data[ends[-1]+1:].copy()

    def finish(self,filename,metadata,complete=True):
        meta=dict(metadata,format='self-hom-pairs',version=1,
            status='complete' if complete and not self.error and self.state[3]==self.limit else 'interrupted',
            conversion_status='not_required',
            shots=int(self.state[3]),expected_shots=self.limit,errors=int(self.state[4]),error=self.error,
            error_details=self.error_details,
            detector_channels=self.channels[:2].tolist(),reference_channel=int(self.channels[2]),
            begin_channel=int(self.channels[3]),end_channel=int(self.channels[4]),
            max_attempt_offset=self.max_offset,arrival_range_ps=self.window.tolist(),
            histogram_bin_ps=self.bin_ps,recorded_cross_crc_pairs=True,
            max_clicks_per_attempt=self.max_clicks,max_pairs=self.max_pairs)
        if complete and self.state[3]!=self.limit:meta['error']=meta['error'] or 'Completed attempt count does not match requested acquisition'
        pairs=np.concatenate(self.parts) if self.parts else np.empty((0,4),dtype=np.int64)
        filename=Path(filename);filename.parent.mkdir(parents=True,exist_ok=True)
        with NamedTemporaryFile(dir=filename.parent,suffix='.tmp',delete=False) as stream:
            temporary=Path(stream.name)
            np.savez(stream,metadata_json=json.dumps(meta),pairs=pairs,arrival_counts=self.hist,
                     arrival_edges_ps=np.arange(self.hist.shape[1]+1)*self.bin_ps+self.window[0])
        os.replace(temporary,filename)
        return meta


def create_pair_measurement(tagger,**options):
    """Lazy native adapter; importing this module never activates hardware."""
    import TimeTagger
    class OnlinePairs(TimeTagger.CustomMeasurement):
        def __init__(self):
            TimeTagger.CustomMeasurement.__init__(self,tagger)
            self.engine=PairAccumulator(**options)
            for channel in self.engine.channels:self.register_channel(channel=int(channel))
            self.finalize_init()
        def clear_impl(self):pass # reset_block replaces data only while stopped.
        def reset_block(self,**new_options):
            """Called only while stopped, in the owning TimeTagger logic thread."""
            replacement=PairAccumulator(**new_options)
            if not np.array_equal(self.engine.channels,replacement.channels):
                raise ValueError('Online HOM input channels cannot change within a histogram session')
            self.engine=replacement
        def close(self):
            self.stop()
            # Vendor CustomMeasurement.mutex holds a back-reference to self.
            # Break that cycle AFTER stop, so native destruction is not deferred
            # to an arbitrary worker thread's cyclic garbage collection.
            mutex=getattr(self,'mutex',None)
            if mutex is not None and getattr(mutex,'iter',None) is self:
                mutex.iter=None
            self.mutex=None
        def __del__(self):
            # The vendor example explicitly requires stop before destruction.
            try:self.stop()
            except Exception:pass
        def on_start(self):pass
        def on_stop(self):pass
        def process(self,incoming_tags,begin_time,end_time):
            try:self.engine.feed(incoming_tags)
            except Exception as exc:self.engine.fail(f'Online pair processing failed: {exc}')
    return OnlinePairs()
